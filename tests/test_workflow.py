"""Workflow tests: time-skipping Temporal env, mocked activities.

Covers: happy path, fail->fix->green, 3 failures -> blocked, questions ->
answers signal, cost cap, and idempotent PR opening across runs.
"""

from __future__ import annotations

import asyncio
import unittest
from typing import Any

from mistralai.workflows import prepare_workflows
from mistralai.workflows.core.sandbox import get_sandbox_restrictions
from mistralai.workflows.testing.test_worker import get_internal_activities
from temporalio.client import WorkflowFailureError
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker
from temporalio.worker.workflow_sandbox import SandboxedWorkflowRunner

from feature_coder.errors import GitHubHardError, GitHubInfraError, InfraError
from feature_coder.models import (
    AgentRunResult,
    ApproverResult,
    CheckRun,
    FileChange,
    Finding,
    IntegrationDiverged,
    JudgeResult,
    PreparedBranch,
    ReviewAxisResult,
    Spec,
    SpecPrUpdate,
    SpecRunResult,
    Ticket,
    TicketReviewResult,
    TicketSplitResult,
    VerifyResult,
)
from feature_coder.pr_body import render_pr_body
from feature_coder.workflows.feature_coder import FeatureCoderWorkflow

SPEC = Spec(spec_id="001", title="Family bank core", status="draft", body="Body with breakdown")
TICKETS_MD = """---
spec_id: "001"
---

# Tickets

## T1: Domain types

- scope: src/domain
- blocked_by: []

## T2: Postgres repo

- scope: src/repo
- blocked_by: [T1]
"""

TICKETS_MD_7 = """---
spec_id: "001"
---

# Tickets

## T1: Domain types

- scope: src/domain
- blocked_by: []

## T2: Postgres repo

- scope: src/repo
- blocked_by: [T1]

## T3: JWT gateway

- scope: src/auth
- blocked_by: [T2]

## T4: POST transactions

- scope: src/tx
- blocked_by: [T3]

## T5: GET transactions

- scope: src/tx
- blocked_by: [T4]

## T6: Angular login

- scope: web/login
- blocked_by: [T5]
- checks: [backend, frontend]

## T7: Angular transactions

- scope: web/tx
- blocked_by: [T6]
- checks: [backend, frontend]
"""

TASK_QUEUE = "feature-coder-test"


def activity_timeout(cost_eur: float) -> ApplicationError:
    return ApplicationError(
        "activity Heartbeat timeout",
        {
            "feature_coder_usage": 1,
            "attempt_cost_eur": cost_eur,
            "total_cost_eur": cost_eur,
        },
        type="TimeoutError",
    )


class FakeBackend:
    """Shared fake GitHub state; records activity calls. PRs keyed by head branch."""

    def __init__(
        self,
        checks_plan: list[bool] | None = None,
        questions: str = "",
        cost: float = 0.1,
        integrated: set[str] | None = None,
        tickets_md: str = TICKETS_MD,
        check_plan: list[str] | None = None,
        runs_plan: list[list[CheckRun]] | None = None,
        run_infra_plan: list[Exception] | None = None,
        agent_infra_plan: list[str] | None = None,
        stop_reason_plan: list[str] | None = None,
        repo_config_text: str = "",
        sync_status: str = "up-to-date",
        token_error: Exception | None = None,
        prepared_branch: PreparedBranch | None = None,
        diverged: IntegrationDiverged | None = None,
        judge_plan: list[bool] | None = None,
        verify_static_ok: bool = True,
        approver_approved: bool = True,
        review_error_findings: bool = False,
        tickets_approved_by_ai: bool = True,
        split_result: TicketSplitResult | None = None,
    ):
        self.checks_plan = list(checks_plan or [True])
        self.check_plan = list(check_plan or ["green"])
        self.runs_plan = runs_plan
        self.run_infra_plan = list(run_infra_plan or [])
        self.agent_infra_plan = list(agent_infra_plan or [])
        self.stop_reason_plan = list(stop_reason_plan or [])
        self._stop_reason_idx = 0
        self.repo_config_text = repo_config_text
        self.sync_status = sync_status
        self.token_error = token_error
        self.prepared_branch = prepared_branch
        self.diverged = diverged
        self.questions = questions
        self.cost = cost
        self.integrated = integrated or set()
        self.tickets_md = tickets_md
        self.judge_plan = list(judge_plan or [])
        self.verify_static_ok = verify_static_ok
        self.approver_approved = approver_approved
        self.review_error_findings = review_error_findings
        self.tickets_approved_by_ai = tickets_approved_by_ai
        self.split_result = split_result
        self.prs: dict[str, str] = {}
        self.pr_bodies: dict[str, str] = {}
        self.calls: list[str] = []
        self.written: dict[str, str] = {}
        self.change_sets: dict[str, list[FileChange]] = {}
        self._check_idx = 0
        self._poll_idx = 0
        self._run_infra_idx = 0
        self._agent_infra_idx = 0
        self._judge_idx = 0
        self.run_generations: list[tuple[str, int]] = []
        self.run_spent: list[float] = []
        self.run_budgets: list[float | None] = []
        self.run_setup_commands: list[tuple[str, ...]] = []
        self.run_check_commands: list[tuple[str, ...]] = []
        self.infra_failed = asyncio.Event()

    def next_check(self) -> bool:
        if self._check_idx < len(self.checks_plan):
            ok = self.checks_plan[self._check_idx]
            self._check_idx += 1
            return ok
        return True


def make_activities(backend: FakeBackend) -> list[Any]:
    from collections.abc import Callable
    from typing import TypeVar

    import temporalio.activity

    F = TypeVar("F", bound=Callable[..., Any])

    def act(fn: F) -> F:
        return temporalio.activity.defn(name=fn.__name__)(fn)

    @act
    async def check_github_token_activity() -> None:
        backend.calls.append("check_github_token")
        if backend.token_error is not None:
            raise backend.token_error

    @act
    async def load_spec(spec_id: str) -> Spec:
        backend.calls.append("load_spec")
        return SPEC

    @act
    async def draft_tickets(spec: Spec) -> str:
        backend.calls.append("draft_tickets")
        return backend.tickets_md

    @act
    async def read_tickets(spec_id: str, branch: str) -> str:
        backend.calls.append(f"read_tickets:{branch}")
        return backend.tickets_md

    @act
    async def write_spec_file(spec_id: str, branch: str, filename: str, content: str) -> str:
        backend.calls.append(f"write_spec_file:{filename}")
        backend.written[filename] = content
        return "sha"

    @act
    async def ensure_branch_activity(base: str, branch: str) -> PreparedBranch:
        backend.calls.append(f"ensure_branch:{branch}")
        if base == "spec/001" and backend.prepared_branch is not None:
            return backend.prepared_branch
        attempt = int(branch.rsplit("-a", 1)[1]) if "-a" in branch else 0
        return PreparedBranch(name=branch, attempt=attempt)

    @act
    async def run_ticket(
        spec: Spec,
        ticket: Ticket,
        branch: str,
        attempt: int,
        fix_report: str,
        idempotency_generation: int = 0,
        spent_before_eur: float = 0.0,
        zone_patterns: tuple[str, ...] = (),
        deny_patterns: tuple[str, ...] = (),
        setup_commands: tuple[str, ...] = (),
        check_commands: tuple[str, ...] = (),
        budget_eur: float | None = None,
    ) -> AgentRunResult:
        backend.calls.append(f"run_ticket:{ticket.id}:a{attempt}")
        backend.run_generations.append((ticket.id, idempotency_generation))
        backend.run_spent.append(spent_before_eur)
        backend.run_budgets.append(budget_eur)
        backend.run_setup_commands.append(setup_commands)
        backend.run_check_commands.append(check_commands)
        if backend._run_infra_idx < len(backend.run_infra_plan):
            error = backend.run_infra_plan[backend._run_infra_idx]
            backend._run_infra_idx += 1
            if backend._run_infra_idx == len(backend.run_infra_plan):
                backend.infra_failed.set()
            raise error
        if backend._agent_infra_idx < len(backend.agent_infra_plan):
            message = backend.agent_infra_plan[backend._agent_infra_idx]
            backend._agent_infra_idx += 1
            if backend._agent_infra_idx == len(backend.agent_infra_plan):
                backend.infra_failed.set()
            return AgentRunResult(
                changes=(FileChange(path="src/ignored.rs", content="must not be written"),),
                report=message,
                questions="this must not become a spec question",
                cost_eur=backend.cost,
                infrastructure_error=message,
            )
        stop_reason = ""
        if backend._stop_reason_idx < len(backend.stop_reason_plan):
            stop_reason = backend.stop_reason_plan[backend._stop_reason_idx]
            backend._stop_reason_idx += 1
        return AgentRunResult(
            changes=(FileChange(path=f"src/{ticket.id}.rs", content="code"),),
            report="did the thing",
            questions=backend.questions if (attempt == 1 and ticket.id == "T1") else "",
            cost_eur=backend.cost,
            stop_reason=stop_reason,
            min_input_tokens=100,
            max_input_tokens=300,
            mean_input_tokens=200,
            total_tokens=5000,
            llm_calls=2,
        )

    @act
    async def write_file_changes_activity(
        branch: str,
        changes: list[FileChange],
        scope: str,
        idempotency_key: str,
        message: str,
        ticket_trailer: str = "",
        zone_patterns: tuple[str, ...] = (),
        deny_patterns: tuple[str, ...] = (),
    ) -> str:
        backend.calls.append(f"write_changes:{branch}:{idempotency_key}")
        backend.change_sets[branch] = changes
        return f"written-sha-{branch}"

    @act
    async def load_repo_config_activity(branch: str) -> str:
        return backend.repo_config_text

    @act
    async def split_ticket_activity(
        spec: Spec,
        ticket: Ticket,
        agent_report: str,
        stop_reason: str,
        spent_before_eur: float = 0.0,
        branch: str = "",
    ) -> TicketSplitResult:
        backend.calls.append(f"split:{ticket.id}")
        return backend.split_result or TicketSplitResult(
            should_split=False,
            reason="no split configured in test",
        )

    @act
    async def sync_branch_activity(branch: str, base_branch: str) -> str:
        backend.calls.append(f"sync_branch:{branch}:{base_branch}")
        return backend.sync_status

    @act
    async def commit_sha(branch: str) -> str:
        backend.calls.append(f"commit_sha:{branch}")
        return f"sha-{branch}"

    @act
    async def poll_checks(sha: str) -> list[CheckRun]:
        backend.calls.append(f"poll_sha:{sha}")
        index = backend._poll_idx
        backend._poll_idx += 1
        if backend.runs_plan is not None:
            runs = backend.runs_plan[
                index if index < len(backend.runs_plan) else len(backend.runs_plan) - 1
            ]
            backend.calls.append("poll_checks:custom")
            return runs
        state = (
            backend.check_plan[index] if index < len(backend.check_plan) else backend.check_plan[-1]
        )
        backend.calls.append(f"poll_checks:{state}")
        if state == "missing":
            return []
        completed = state in ("green", "red")
        conclusion = "success" if state == "green" else "failure" if state == "red" else ""
        runs = [
            CheckRun(
                name="backend",
                status="completed" if completed else "in_progress",
                conclusion=conclusion,
                log="failing job log excerpt" if state == "red" else "",
                id=index + 1,
                started_at=str(index + 1),
            ),
            CheckRun(
                name="frontend",
                status="completed" if completed else "in_progress",
                conclusion="success" if state == "red" else conclusion,
                id=index + 1001,
                started_at=str(index + 1),
            ),
        ]
        return runs

    @act
    async def protected_check(base: str, head: str) -> bool:
        backend.calls.append("protected_check")
        backend.calls.append(f"protected_head:{head}")
        return True

    @act
    async def judge_ticket(
        spec: Spec,
        ticket: Ticket,
        spec_branch: str,
        ticket_branch: str,
        ci_log: str,
        agent_report: str,
        spent_before_eur: float = 0.0,
    ) -> JudgeResult:
        backend.calls.append(f"judge:{ticket.id}:{ticket_branch}")
        coherent = True
        if backend._judge_idx < len(backend.judge_plan):
            coherent = backend.judge_plan[backend._judge_idx]
            backend._judge_idx += 1
        return JudgeResult(
            coherent=coherent,
            findings=(),
            feedback="" if coherent else "judge: not coherent with ticket scope",
            cost_eur=0.0,
        )

    @act
    async def verify_static(
        spec_branch: str,
        base_branch: str,
        max_lines: int = 5000,
        max_files: int = 50,
        pr_number: int | None = None,
    ) -> VerifyResult:
        backend.calls.append(f"verify_static:{spec_branch}:pr={pr_number}")
        return VerifyResult(
            static_ok=backend.verify_static_ok,
            static_log="" if backend.verify_static_ok else "static check failed",
            ci_state="",
            ci_log="",
        )

    @act
    async def read_text_activity(path: str, branch: str) -> str:
        backend.calls.append(f"read_text:{path}:{branch}")
        return ""

    @act
    async def review_axis(
        axis: str,
        spec: Spec,
        tickets_md: str,
        agents_md: str,
        spec_branch: str,
        verify_log: str,
        spent_before_eur: float = 0.0,
        pr_number: int | None = None,
    ) -> ReviewAxisResult:
        backend.calls.append(f"review_axis:{axis}:pr={pr_number}")
        findings: tuple[Finding, ...] = ()
        if backend.review_error_findings and axis == "standards":
            findings = (
                Finding(
                    severity="error",
                    file="src/auth.rs",
                    line=42,
                    message="SQL injection vulnerability in login query",
                ),
            )
        return ReviewAxisResult(
            axis=axis,
            findings=findings,
            summary=f"{axis} review: {'1 error found' if findings else 'no findings'}",
            cost_eur=0.0,
        )

    @act
    async def post_pr_comment_activity(pr_url: str, body: str) -> None:
        backend.calls.append(f"post_comment:{pr_url}")

    @act
    async def create_issue_activity(
        title: str,
        body: str,
        labels: list[str] | None = None,
    ) -> str:
        backend.calls.append(f"create_issue:{title}:labels={labels}")
        return "https://github.com/x/y/issues/42"

    @act
    async def review_tickets_activity(
        spec: Spec,
        tickets_md: str,
        spent_before_eur: float = 0.0,
    ) -> TicketReviewResult:
        backend.calls.append("review_tickets")
        return TicketReviewResult(
            approved=backend.tickets_approved_by_ai,
            feedback="Tickets look good" if backend.tickets_approved_by_ai else "Tickets need work",
            cost_eur=0.0,
        )

    @act
    async def approve_and_merge_activity(
        spec: Spec,
        tickets_md: str,
        spec_branch: str,
        pr_url: str,
        standards_summary: str,
        standards_findings: str,
        spec_summary: str,
        spec_findings: str,
        danger_level: str,
        danger_reasons: str,
        ci_state: str,
        auto_merge: bool,
        spent_before_eur: float = 0.0,
        read_only: bool = False,
        pr_number: int | None = None,
        human_triggers: tuple[str, ...] = (),
    ) -> ApproverResult:
        backend.calls.append(
            f"approver:auto_merge={auto_merge}:read_only={read_only}:pr={pr_number}"
        )
        approved = backend.approver_approved
        merged = (
            approved
            and auto_merge
            and danger_level == "low"
            and ci_state == "green"
            and not read_only
            and not human_triggers
        )
        return ApproverResult(
            approved=approved,
            merged=merged,
            comments="approver: looks good" if approved else "approver: not safe to merge",
            cost_eur=0.0,
        )

    @act
    async def get_pr_head_branch_activity(pr_number: int) -> str:
        backend.calls.append(f"get_pr_head:{pr_number}")
        return "spec/001"

    @act
    async def get_pr_base_branch_activity(pr_number: int) -> str:
        backend.calls.append(f"get_pr_base:{pr_number}")
        return "main"

    @act
    async def fast_forward_activity(
        target: str,
        source: str,
        expected_sha: str | None = None,
    ) -> IntegrationDiverged | None:
        backend.calls.append(f"ff:{source}->{target}")
        backend.calls.append(f"ff_sha:{expected_sha}")
        return backend.diverged

    @act
    async def ticket_integrated(spec_branch: str, spec_id: str, ticket_id: str) -> bool:
        backend.calls.append(f"ticket_integrated:{ticket_id}")
        return ticket_id in backend.integrated

    @act
    async def open_pr_activity(head: str, base: str, title: str, update: SpecPrUpdate) -> str:
        del base, title
        backend.calls.append(f"open_pr:{head}:create={update.create}")
        if head not in backend.prs and not update.create:
            return ""
        body = render_pr_body(backend.pr_bodies.get(head), update)
        backend.pr_bodies[head] = body
        if head not in backend.prs:
            backend.prs[head] = f"https://github.com/x/y/pull/{len(backend.prs) + 1}"
        return backend.prs[head]

    return [
        check_github_token_activity,
        load_spec,
        load_repo_config_activity,
        draft_tickets,
        read_tickets,
        write_spec_file,
        ensure_branch_activity,
        run_ticket,
        write_file_changes_activity,
        commit_sha,
        poll_checks,
        protected_check,
        judge_ticket,
        verify_static,
        read_text_activity,
        review_axis,
        post_pr_comment_activity,
        create_issue_activity,
        review_tickets_activity,
        split_ticket_activity,
        sync_branch_activity,
        approve_and_merge_activity,
        get_pr_head_branch_activity,
        get_pr_base_branch_activity,
        fast_forward_activity,
        open_pr_activity,
        ticket_integrated,
    ]


class WorkflowTestCase(unittest.IsolatedAsyncioTestCase):
    async def _run_workflow(
        self,
        backend: FakeBackend,
        workflow_id: str,
        cap_eur: float | None = 2.0,
        max_tickets: int | None = None,
        infra_backoff_base_seconds: int | None = None,
        ci_timeout_seconds: int | None = None,
        auto_merge: bool = False,
        calibration_pr: int | None = None,
        auto_approve_tickets: bool = False,
        signal_after_start: Any = None,
        ticket_cap_eur: float | None = None,
    ) -> SpecRunResult:
        env = await WorkflowEnvironment.start_time_skipping()
        try:
            client = env.client

            async def serve() -> Any:
                with prepare_workflows([FeatureCoderWorkflow]) as prepared:
                    acts = make_activities(backend) + get_internal_activities()
                    runner = SandboxedWorkflowRunner(restrictions=get_sandbox_restrictions())
                    async with Worker(
                        client,
                        task_queue=TASK_QUEUE,
                        workflows=prepared,
                        activities=acts,
                        workflow_runner=runner,
                    ):
                        wf_cls: Any = prepared[0]
                        input_data: dict[str, Any] = {"spec_id": "001"}
                        if cap_eur is not None:
                            input_data["cap_eur"] = cap_eur
                        if ticket_cap_eur is not None:
                            input_data["ticket_cap_eur"] = ticket_cap_eur
                        if max_tickets is not None:
                            input_data["max_tickets"] = max_tickets
                        if infra_backoff_base_seconds is not None:
                            input_data["infra_backoff_base_seconds"] = infra_backoff_base_seconds
                        if ci_timeout_seconds is not None:
                            input_data["ci_timeout_seconds"] = ci_timeout_seconds
                        if auto_merge:
                            input_data["auto_merge"] = auto_merge
                        if calibration_pr is not None:
                            input_data["calibration_pr"] = calibration_pr
                        if not auto_approve_tickets:
                            input_data["auto_approve_tickets"] = False
                        handle: Any = await client.start_workflow(
                            wf_cls,
                            input_data,
                            id=workflow_id,
                            task_queue=TASK_QUEUE,
                        )
                        if signal_after_start is not None:
                            await asyncio.sleep(0.2)
                            await signal_after_start(handle)
                        return await handle.result()

            raw = await serve()
            return self._as_result(raw)
        finally:
            await env.shutdown()

    @staticmethod
    def _as_result(raw: Any) -> SpecRunResult:
        from feature_coder.models import TicketResult

        if isinstance(raw, SpecRunResult):
            return raw
        if isinstance(raw, dict) and set(raw) == {"result"}:
            raw = raw["result"]
        return SpecRunResult(
            spec_id=raw["spec_id"],
            status=raw["status"],
            pr_url=raw.get("pr_url", ""),
            tickets=[TicketResult(**t) for t in raw.get("tickets", [])],
            total_cost_eur=raw.get("total_cost_eur", 0.0),
            total_tokens=raw.get("total_tokens", 0),
            min_input_tokens=raw.get("min_input_tokens", 0),
            max_input_tokens=raw.get("max_input_tokens", 0),
            mean_input_tokens=raw.get("mean_input_tokens", 0),
            total_llm_calls=raw.get("total_llm_calls", 0),
            context_resets=raw.get("context_resets", 0),
            calibration_standards_json=raw.get("calibration_standards_json", ""),
            calibration_spec_review_json=raw.get("calibration_spec_review_json", ""),
            calibration_danger_rating_json=raw.get("calibration_danger_rating_json", ""),
            calibration_approver_json=raw.get("calibration_approver_json", ""),
        )

    async def test_happy_path(self) -> None:
        backend = FakeBackend()
        result = await self._run_workflow(
            backend, "wf-happy", signal_after_start=lambda h: h.signal("tickets_approved")
        )
        self.assertEqual(result.status, "completed")
        self.assertIn("sync_branch:spec/001:main", backend.calls)
        self.assertEqual(result.status, "completed")
        self.assertEqual(len(result.tickets), 2)
        self.assertTrue(all(t.status == "green" and t.attempts == 1 for t in result.tickets))
        self.assertTrue(result.pr_url.startswith("https://"))
        self.assertIn("open_pr:spec/001:create=True", backend.calls)
        self.assertEqual(backend.calls[0], "check_github_token")
        written_sha = "written-sha-ticket/001-T1-a1"
        self.assertEqual(result.tickets[0].commit_sha, written_sha)
        self.assertIn(f"poll_sha:{written_sha}", backend.calls)
        self.assertIn(f"protected_head:{written_sha}", backend.calls)
        self.assertIn(f"ff_sha:{written_sha}", backend.calls)
        self.assertIn(
            "write_changes:ticket/001-T1-a1:feature-coder-write/001/T1/a1",
            backend.calls,
        )
        self.assertNotIn("commit_sha:ticket/001-T1-a1", backend.calls)
        self.assertEqual(
            backend.change_sets["ticket/001-T1-a1"],
            [FileChange(path="src/T1.rs", content="code")],
        )

    async def test_token_preflight_failure_stops_before_other_io(self) -> None:
        backend = FakeBackend(
            token_error=GitHubHardError(
                "GITHUB_TOKEN expired, revoked, or invalid",
                status_code=401,
                body_excerpt="Bad credentials",
            )
        )

        with self.assertRaises(WorkflowFailureError) as raised:
            await self._run_workflow(backend, "wf-token-preflight")

        self.assertEqual(backend.calls, ["check_github_token"])
        messages: list[str] = []
        current: BaseException | None = raised.exception
        while current is not None:
            messages.append(str(current))
            current = current.__cause__
        self.assertIn("GITHUB_TOKEN expired, revoked, or invalid", "\n".join(messages))

    async def test_red_non_required_check_is_reported_and_ignored(self) -> None:
        backend = FakeBackend(
            runs_plan=[
                [
                    CheckRun(name="backend", status="completed", conclusion="success", id=1),
                    CheckRun(
                        name="frontend",
                        status="completed",
                        conclusion="failure",
                        log="frontend failed",
                        id=2,
                    ),
                ],
                [
                    CheckRun(name="backend", status="completed", conclusion="success", id=1),
                    CheckRun(
                        name="frontend",
                        status="completed",
                        conclusion="failure",
                        log="frontend failed",
                        id=2,
                    ),
                ],
                [
                    CheckRun(name="backend", status="completed", conclusion="success", id=3),
                    CheckRun(name="frontend", status="completed", conclusion="success", id=4),
                ],
            ]
        )
        result = await self._run_workflow(
            backend, "wf-ignored-check", signal_after_start=lambda h: h.signal("tickets_approved")
        )
        self.assertEqual(result.status, "completed")
        self.assertTrue(all(t.attempts == 1 for t in result.tickets))
        self.assertIn("frontend", result.tickets[0].report)
        self.assertIn("ignored", result.tickets[0].report)

    async def test_infra_failure_then_recovery_preserves_attempt(self) -> None:
        backend = FakeBackend(
            run_infra_plan=[
                GitHubInfraError(
                    "infra: GitHub 503: unavailable",
                    status_code=503,
                    body_excerpt="unavailable",
                ),
                RuntimeError("SandboxProxyInitialSetupError: Koyeb 500"),
                RuntimeError("sandbox 500: unavailable"),
            ]
        )
        result = await self._run_workflow(
            backend, "wf-infra-recovery", signal_after_start=lambda h: h.signal("tickets_approved")
        )
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.tickets[0].attempts, 1)
        self.assertEqual(backend.calls.count("run_ticket:T1:a1"), 4)
        self.assertNotIn("run_ticket:T1:a2", backend.calls)

    async def test_timed_out_agent_usage_is_recovered_before_retry(self) -> None:
        backend = FakeBackend(
            run_infra_plan=[activity_timeout(0.75)],
            cost=0.5,
        )

        result = await self._run_workflow(
            backend,
            "wf-timeout-cost-recovery",
            signal_after_start=lambda h: h.signal("tickets_approved"),
        )

        self.assertEqual(result.status, "completed")
        self.assertEqual(backend.calls.count("run_ticket:T1:a1"), 2)
        self.assertEqual(backend.run_spent[:2], [0.0, 0.75])
        self.assertAlmostEqual(result.total_cost_eur, 1.75)

    async def test_recovered_timeout_usage_enforces_cap_without_retry(self) -> None:
        backend = FakeBackend(run_infra_plan=[activity_timeout(1.5)])

        result = await self._run_workflow(
            backend,
            "wf-timeout-cost-cap",
            cap_eur=1.0,
            signal_after_start=lambda h: h.signal("tickets_approved"),
        )

        self.assertEqual(result.status, "capped")
        self.assertEqual(backend.calls.count("run_ticket:T1:a1"), 1)
        self.assertAlmostEqual(result.total_cost_eur, 1.5)

    async def test_4xx_stops_run_without_retry(self) -> None:
        backend = FakeBackend(
            run_infra_plan=[
                GitHubHardError(
                    "GitHub PATCH /refs failed with 422: fast-forward refused",
                    status_code=422,
                    body_excerpt="fast-forward refused",
                )
            ]
        )

        with self.assertRaises(WorkflowFailureError) as raised:
            await self._run_workflow(
                backend,
                "wf-hard-error",
                signal_after_start=lambda h: h.signal("tickets_approved"),
            )

        messages: list[str] = []
        current: BaseException | None = raised.exception
        while current is not None:
            messages.append(str(current))
            current = current.__cause__
        error_text = "\n".join(messages)
        self.assertIn("422", error_text)
        self.assertIn("fast-forward refused", error_text)
        self.assertEqual(backend.calls.count("run_ticket:T1:a1"), 1)
        self.assertFalse(any(call.startswith("open_pr:") for call in backend.calls))

    async def test_five_infra_failures_pause_then_resume(self) -> None:
        backend = FakeBackend(run_infra_plan=[InfraError("infra: sandbox 500") for _ in range(5)])
        statuses: list[str] = []

        async def signals(handle: Any) -> None:
            await handle.signal("tickets_approved")
            await asyncio.wait_for(backend.infra_failed.wait(), timeout=10)
            for _ in range(20):
                status = await handle.query("get_status")
                statuses.append(status)
                if status == "infra_unavailable":
                    break
                await asyncio.sleep(0.05)
            await handle.signal("resume")

        result = await self._run_workflow(
            backend,
            "wf-infra-resume",
            infra_backoff_base_seconds=0,
            signal_after_start=signals,
        )
        self.assertIn("infra_unavailable", statuses)
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.tickets[0].attempts, 1)
        self.assertEqual(backend.calls.count("run_ticket:T1:a1"), 6)
        self.assertNotIn("run_ticket:T1:a2", backend.calls)
        self.assertEqual(
            [generation for ticket, generation in backend.run_generations if ticket == "T1"],
            [0, 0, 0, 0, 0, 0],
        )

    async def test_agent_infra_failures_pause_without_questions_or_attempt(self) -> None:
        backend = FakeBackend(agent_infra_plan=["file_system unavailable" for _ in range(5)])
        statuses: list[str] = []

        async def signals(handle: Any) -> None:
            await handle.signal("tickets_approved")
            await asyncio.wait_for(backend.infra_failed.wait(), timeout=10)
            for _ in range(20):
                status = await handle.query("get_status")
                statuses.append(status)
                if status == "infra_unavailable":
                    break
                await asyncio.sleep(0.05)
            await handle.signal("resume")

        result = await self._run_workflow(
            backend,
            "wf-agent-infra-resume",
            infra_backoff_base_seconds=0,
            signal_after_start=signals,
        )

        self.assertIn("infra_unavailable", statuses)
        self.assertEqual(result.tickets[0].attempts, 1)
        self.assertEqual(backend.calls.count("run_ticket:T1:a1"), 6)
        self.assertNotIn("run_ticket:T1:a2", backend.calls)
        self.assertEqual(
            [generation for ticket, generation in backend.run_generations if ticket == "T1"],
            [0, 1, 2, 3, 4, 5],
        )
        self.assertNotIn("questions.md", backend.written)
        self.assertAlmostEqual(result.tickets[0].cost_eur, 0.6)
        self.assertAlmostEqual(result.total_cost_eur, 0.7)

    async def test_agent_infra_cost_enforces_cap(self) -> None:
        backend = FakeBackend(
            agent_infra_plan=["file_system unavailable" for _ in range(5)],
            cost=0.5,
        )

        result = await self._run_workflow(
            backend,
            "wf-agent-infra-cap",
            cap_eur=1.0,
            infra_backoff_base_seconds=0,
            signal_after_start=lambda h: h.signal("tickets_approved"),
        )

        self.assertEqual(result.status, "capped")
        self.assertAlmostEqual(result.total_cost_eur, 1.0)
        self.assertEqual(result.tickets[0].attempts, 0)
        self.assertAlmostEqual(result.tickets[0].cost_eur, 1.0)
        self.assertEqual(backend.calls.count("run_ticket:T1:a1"), 2)
        self.assertEqual(
            [generation for ticket, generation in backend.run_generations if ticket == "T1"],
            [0, 1],
        )
        self.assertFalse(any(call.startswith("write_changes:") for call in backend.calls))
        self.assertIn("open_pr:spec/001:create=False", backend.calls)
        self.assertEqual(backend.prs, {})
        self.assertNotIn("questions.md", backend.written)

    async def test_prepared_attempt_branch_is_used(self) -> None:
        backend = FakeBackend(prepared_branch=PreparedBranch(name="ticket/001-T1-a2", attempt=2))

        result = await self._run_workflow(
            backend,
            "wf-prepared-branch",
            max_tickets=1,
            signal_after_start=lambda h: h.signal("tickets_approved"),
        )

        self.assertEqual(result.status, "paused_max_tickets")
        self.assertEqual(result.tickets[0].attempts, 2)
        self.assertIn("run_ticket:T1:a2", backend.calls)
        self.assertNotIn("run_ticket:T1:a1", backend.calls)
        self.assertIn(
            "write_changes:ticket/001-T1-a2:feature-coder-write/001/T1/a2",
            backend.calls,
        )

    async def test_prepared_attempt_above_cap_blocks_before_agent_run(self) -> None:
        backend = FakeBackend(prepared_branch=PreparedBranch(name="ticket/001-T1-a4", attempt=4))

        result = await self._run_workflow(
            backend,
            "wf-prepared-branch-over-cap",
            max_tickets=1,
            signal_after_start=lambda h: h.signal("tickets_approved"),
        )

        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.pr_url, "")
        self.assertEqual(result.tickets[0].status, "blocked")
        self.assertEqual(result.tickets[0].attempts, 0)
        self.assertIn("3-attempt limit", result.tickets[0].report)
        self.assertFalse(any(call.startswith("run_ticket:") for call in backend.calls))
        self.assertFalse(any(call.startswith("write_changes:") for call in backend.calls))
        self.assertIn("open_pr:spec/001:create=False", backend.calls)
        self.assertEqual(backend.prs, {})

    async def test_integration_divergence_returns_status_and_both_shas(self) -> None:
        source_sha = "written-sha-ticket/001-T1-a1"
        backend = FakeBackend(
            diverged=IntegrationDiverged(
                target_sha="spec-sha",
                source_sha=source_sha,
                message="Update is not a fast forward",
            )
        )

        result = await self._run_workflow(
            backend,
            "wf-integration-diverged",
            max_tickets=1,
            signal_after_start=lambda h: h.signal("tickets_approved"),
        )

        self.assertEqual(result.status, "integration_diverged")
        self.assertEqual(result.pr_url, "")
        ticket = result.tickets[0]
        self.assertEqual(ticket.status, "integration_diverged")
        self.assertEqual(ticket.attempts, 0)
        self.assertEqual(ticket.commit_sha, source_sha)
        self.assertIn("spec-sha", ticket.report)
        self.assertIn(source_sha, ticket.report)
        self.assertIn("integration_diverged", ticket.report)
        self.assertIn("open_pr:spec/001:create=False", backend.calls)
        self.assertEqual(backend.prs, {})

    async def test_fail_fix_then_green(self) -> None:
        backend = FakeBackend(check_plan=["red", "red", "green"])
        result = await self._run_workflow(
            backend, "wf-fix", signal_after_start=lambda h: h.signal("tickets_approved")
        )
        self.assertEqual(result.status, "completed")
        t1 = result.tickets[0]
        self.assertEqual(t1.status, "green")
        self.assertEqual(t1.attempts, 3)

    async def test_three_failures_blocked(self) -> None:
        backend = FakeBackend(check_plan=["red", "red", "red"])
        result = await self._run_workflow(
            backend, "wf-blocked", signal_after_start=lambda h: h.signal("tickets_approved")
        )
        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.tickets[0].status, "blocked")
        self.assertEqual(result.tickets[0].attempts, 3)

    async def test_judge_rejects_then_accepts(self) -> None:
        backend = FakeBackend(judge_plan=[False, True])
        result = await self._run_workflow(
            backend, "wf-judge-fix", signal_after_start=lambda h: h.signal("tickets_approved")
        )
        self.assertEqual(result.status, "completed")
        t1 = result.tickets[0]
        self.assertEqual(t1.status, "green")
        self.assertEqual(t1.attempts, 2)
        judge_calls_t1 = [c for c in backend.calls if c.startswith("judge:T1:")]
        self.assertEqual(len(judge_calls_t1), 2)

    async def test_judge_rejects_three_times_blocks(self) -> None:
        backend = FakeBackend(judge_plan=[False, False, False])
        result = await self._run_workflow(
            backend, "wf-judge-blocked", signal_after_start=lambda h: h.signal("tickets_approved")
        )
        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.tickets[0].status, "blocked")
        self.assertEqual(result.tickets[0].attempts, 3)

    async def test_judge_not_called_when_ci_red(self) -> None:
        backend = FakeBackend(check_plan=["red", "green"])
        result = await self._run_workflow(
            backend, "wf-judge-skip", signal_after_start=lambda h: h.signal("tickets_approved")
        )
        self.assertEqual(result.status, "completed")
        judge_calls_t1 = [c for c in backend.calls if c.startswith("judge:T1:")]
        self.assertEqual(len(judge_calls_t1), 1)

    async def test_verify_static_failure_blocks_pr(self) -> None:
        backend = FakeBackend(verify_static_ok=False)
        result = await self._run_workflow(
            backend, "wf-verify-fail", signal_after_start=lambda h: h.signal("tickets_approved")
        )
        self.assertEqual(result.status, "verify_failed")
        self.assertEqual(result.pr_url, "")
        self.assertIn("verify.md", backend.written)
        self.assertIn("verify_static:spec/001:pr=None", backend.calls)
        self.assertNotIn("open_pr:spec/001", " ".join(backend.calls))

    async def test_verify_ci_failure_blocks_pr(self) -> None:
        backend = FakeBackend(
            runs_plan=[
                [CheckRun(name="backend", status="completed", conclusion="success", id=1)],
                [CheckRun(name="backend", status="completed", conclusion="success", id=2)],
                [
                    CheckRun(name="backend", status="completed", conclusion="success", id=3),
                    CheckRun(name="frontend", status="completed", conclusion="failure", id=4),
                ],
            ]
        )
        result = await self._run_workflow(
            backend, "wf-verify-ci-fail", signal_after_start=lambda h: h.signal("tickets_approved")
        )
        self.assertEqual(result.status, "verify_failed")
        self.assertEqual(result.pr_url, "")
        self.assertIn("verify.md", backend.written)

    async def test_verify_skipped_when_blocked(self) -> None:
        backend = FakeBackend(check_plan=["red", "red", "red"])
        result = await self._run_workflow(
            backend, "wf-verify-skip", signal_after_start=lambda h: h.signal("tickets_approved")
        )
        self.assertEqual(result.status, "blocked")
        self.assertFalse(any(c.startswith("verify_static:") for c in backend.calls))

    async def test_review_comment_posted_on_completed_pr(self) -> None:
        backend = FakeBackend()
        result = await self._run_workflow(
            backend, "wf-review", signal_after_start=lambda h: h.signal("tickets_approved")
        )
        self.assertEqual(result.status, "completed")
        self.assertTrue(any(c.startswith("review_axis:standards") for c in backend.calls))
        self.assertTrue(any(c.startswith("review_axis:spec") for c in backend.calls))
        comment_calls = [c for c in backend.calls if c.startswith("post_comment:")]
        self.assertEqual(len(comment_calls), 1)

    async def test_review_skipped_when_verify_failed(self) -> None:
        backend = FakeBackend(verify_static_ok=False)
        result = await self._run_workflow(
            backend, "wf-review-skip", signal_after_start=lambda h: h.signal("tickets_approved")
        )
        self.assertEqual(result.status, "verify_failed")
        self.assertFalse(any(c.startswith("review_axis:") for c in backend.calls))

    async def test_approver_runs_after_review(self) -> None:
        backend = FakeBackend()
        result = await self._run_workflow(
            backend, "wf-approver", signal_after_start=lambda h: h.signal("tickets_approved")
        )
        self.assertEqual(result.status, "completed")
        approver_calls = [c for c in backend.calls if c.startswith("approver:")]
        self.assertEqual(len(approver_calls), 1)
        self.assertIn("approver:auto_merge=False", approver_calls[0])

    async def test_approver_rejection_sets_awaiting_human_merge(self) -> None:
        backend = FakeBackend(approver_approved=False)
        result = await self._run_workflow(
            backend, "wf-approver-reject", signal_after_start=lambda h: h.signal("tickets_approved")
        )
        self.assertEqual(result.status, "awaiting_human_merge")

    async def test_auto_merge_true_but_approver_rejects(self) -> None:
        backend = FakeBackend(approver_approved=False)
        result = await self._run_workflow(
            backend,
            "wf-approver-auto-reject",
            auto_merge=True,
            signal_after_start=lambda h: h.signal("tickets_approved"),
        )
        self.assertEqual(result.status, "awaiting_human_merge")
        approver_calls = [c for c in backend.calls if c.startswith("approver:")]
        self.assertIn("approver:auto_merge=True", approver_calls[0])

    async def test_calibration_mode_read_only(self) -> None:
        backend = FakeBackend()
        result = await self._run_workflow(
            backend,
            "wf-calibration",
            calibration_pr=9,
        )
        self.assertEqual(result.status, "calibrating")
        self.assertIn("pull/9", result.pr_url)
        self.assertIn("get_pr_head:9", backend.calls)
        self.assertIn("get_pr_base:9", backend.calls)
        self.assertTrue(any(c.startswith("review_axis:standards") for c in backend.calls))
        self.assertTrue(any(c.startswith("review_axis:spec") for c in backend.calls))
        approver_calls = [c for c in backend.calls if c.startswith("approver:")]
        self.assertEqual(len(approver_calls), 1)
        self.assertIn("read_only=True", approver_calls[0])
        self.assertNotEqual(result.calibration_standards_json, "")
        self.assertNotEqual(result.calibration_spec_review_json, "")
        self.assertNotEqual(result.calibration_danger_rating_json, "")
        self.assertNotEqual(result.calibration_approver_json, "")
        import json

        standards = json.loads(result.calibration_standards_json)
        self.assertEqual(standards["axis"], "standards")

    async def test_calibration_no_side_effects(self) -> None:
        backend = FakeBackend()
        result = await self._run_workflow(
            backend,
            "wf-calibration-no-side-effects",
            calibration_pr=9,
        )
        self.assertEqual(result.status, "calibrating")
        self.assertNotIn("open_pr:spec/001", " ".join(backend.calls))
        self.assertNotIn("post_comment:", " ".join(backend.calls))
        comment_calls = [c for c in backend.calls if c.startswith("post_comment:")]
        self.assertEqual(len(comment_calls), 0)
        self.assertNotIn("run_ticket:", " ".join(backend.calls))

    async def test_calibration_skips_ticket_loop(self) -> None:
        backend = FakeBackend()
        result = await self._run_workflow(
            backend,
            "wf-calibration-no-tickets",
            calibration_pr=9,
        )
        self.assertEqual(result.status, "calibrating")
        ticket_calls = [c for c in backend.calls if c.startswith("run_ticket:")]
        self.assertEqual(len(ticket_calls), 0)
        self.assertEqual(len(result.tickets), 0)

    async def test_calibration_creates_bug_ticket_on_error_findings(self) -> None:
        backend = FakeBackend(review_error_findings=True)
        result = await self._run_workflow(
            backend,
            "wf-calibration-bug-ticket",
            calibration_pr=9,
        )
        self.assertEqual(result.status, "calibrating")
        issue_calls = [c for c in backend.calls if c.startswith("create_issue:")]
        self.assertEqual(len(issue_calls), 1)
        self.assertIn("Priority bugs", issue_calls[0])
        self.assertIn("bug", issue_calls[0])
        self.assertIn("priority", issue_calls[0])

    async def test_calibration_no_bug_ticket_without_errors(self) -> None:
        backend = FakeBackend(review_error_findings=False)
        result = await self._run_workflow(
            backend,
            "wf-calibration-no-bug",
            calibration_pr=9,
        )
        self.assertEqual(result.status, "calibrating")
        issue_calls = [c for c in backend.calls if c.startswith("create_issue:")]
        self.assertEqual(len(issue_calls), 0)

    async def test_blocked_run_updates_existing_pr_without_creating_one(self) -> None:
        backend = FakeBackend(check_plan=["red"])
        backend.prs["spec/001"] = "https://github.com/x/y/pull/9"
        backend.pr_bodies["spec/001"] = "Total cost: EUR 0.2500"

        result = await self._run_workflow(
            backend,
            "wf-blocked-existing-pr",
            signal_after_start=lambda h: h.signal("tickets_approved"),
        )

        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.pr_url, "https://github.com/x/y/pull/9")
        self.assertEqual(len(backend.prs), 1)
        self.assertIn("open_pr:spec/001:create=False", backend.calls)
        body = backend.pr_bodies["spec/001"]
        self.assertIn("status: blocked", body)
        self.assertIn("Total recorded cost: EUR 0.5500", body)

    async def test_questions_end_workflow_with_questions_raised(self) -> None:
        backend = FakeBackend(questions="Why is the sky blue?", check_plan=["green"])

        result = await self._run_workflow(
            backend,
            "wf-q",
            signal_after_start=lambda h: h.signal("tickets_approved"),
        )
        self.assertEqual(result.status, "questions_raised")
        self.assertIn("questions.md", backend.written)
        self.assertIn("Why is the sky blue?", backend.written["questions.md"])

    async def test_ai_ticket_approval_approved_proceeds(self) -> None:
        backend = FakeBackend(tickets_approved_by_ai=True)
        result = await self._run_workflow(
            backend,
            "wf-ai-approve",
            auto_approve_tickets=True,
        )
        self.assertEqual(result.status, "completed")
        self.assertIn("review_tickets", backend.calls)

    async def test_ai_ticket_approval_rejected_ends_workflow(self) -> None:
        backend = FakeBackend(tickets_approved_by_ai=False)
        result = await self._run_workflow(
            backend,
            "wf-ai-reject",
            auto_approve_tickets=True,
        )
        self.assertEqual(result.status, "tickets_rejected")
        self.assertIn("review_tickets", backend.calls)
        self.assertIn("ticket_review.md", backend.written)
        ticket_calls = [c for c in backend.calls if c.startswith("run_ticket:")]
        self.assertEqual(len(ticket_calls), 0)

    async def test_cost_cap(self) -> None:
        backend = FakeBackend(cost=1.5)
        result = await self._run_workflow(
            backend,
            "wf-cap",
            cap_eur=2.0,
            signal_after_start=lambda h: h.signal("tickets_approved"),
        )
        self.assertEqual(result.status, "capped")
        self.assertGreaterEqual(result.total_cost_eur, 2.0)

    async def test_per_ticket_budget_caps_before_retry(self) -> None:
        backend = FakeBackend(cost=0.5, check_plan=["red"])
        result = await self._run_workflow(
            backend,
            "wf-ticket-cap",
            cap_eur=10.0,
            ticket_cap_eur=0.3,
            signal_after_start=lambda h: h.signal("tickets_approved"),
        )
        self.assertEqual(result.status, "capped")
        self.assertEqual(len(result.tickets), 1)
        ticket = result.tickets[0]
        self.assertEqual(ticket.status, "blocked")
        self.assertIn("per-ticket budget", ticket.report)
        self.assertEqual(ticket.attempts, 1)
        ticket_runs = [c for c in backend.calls if c.startswith("run_ticket:")]
        self.assertEqual(len(ticket_runs), 1)

    async def test_budget_exhausted_stop_reason_caps_ticket(self) -> None:
        backend = FakeBackend(cost=0.1, stop_reason_plan=["budget_exhausted"])
        result = await self._run_workflow(
            backend,
            "wf-budget-exhausted",
            cap_eur=10.0,
            ticket_cap_eur=0.6,
            signal_after_start=lambda h: h.signal("tickets_approved"),
        )
        self.assertEqual(result.status, "capped")
        self.assertEqual(len(result.tickets), 1)
        ticket = result.tickets[0]
        self.assertEqual(ticket.status, "blocked")
        self.assertIn("per-ticket budget", ticket.report)

    async def test_default_run_cap_computed_from_ticket_count(self) -> None:
        # 2 tickets x 0.5 EUR x 1.2 overhead = 1.2 EUR computed run cap.
        # T1 goes green (0.7), T2's spend (1.4 total) crosses the computed cap.
        backend = FakeBackend(cost=0.7)
        result = await self._run_workflow(
            backend,
            "wf-default-cap",
            cap_eur=None,
            ticket_cap_eur=0.5,
            signal_after_start=lambda h: h.signal("tickets_approved"),
        )
        self.assertEqual(result.status, "capped")
        self.assertEqual(result.tickets[0].status, "green")
        self.assertAlmostEqual(result.total_cost_eur, 1.4)

    async def test_explicit_cap_overrides_computed_default(self) -> None:
        # Same spend as the computed-default test, but an explicit cap of 2.0
        # lets both tickets go green.
        backend = FakeBackend(cost=0.7)
        result = await self._run_workflow(
            backend,
            "wf-explicit-cap",
            cap_eur=2.0,
            ticket_cap_eur=0.5,
            signal_after_start=lambda h: h.signal("tickets_approved"),
        )
        self.assertEqual(result.status, "completed")
        self.assertEqual([t.status for t in result.tickets], ["green", "green"])

    async def test_default_run_cap_stops_mid_run(self) -> None:
        # Computed cap 1.2 EUR; T1 green (0.7), T2 fails CI (1.4 total) and
        # the retry is blocked by the run cap.
        backend = FakeBackend(cost=0.7, check_plan=["green", "red"])
        result = await self._run_workflow(
            backend,
            "wf-default-cap-stop",
            cap_eur=None,
            ticket_cap_eur=0.5,
            signal_after_start=lambda h: h.signal("tickets_approved"),
        )
        self.assertEqual(result.status, "capped")

    async def test_usage_stats_aggregated(self) -> None:
        backend = FakeBackend()
        result = await self._run_workflow(
            backend,
            "wf-usage-stats",
            signal_after_start=lambda h: h.signal("tickets_approved"),
        )
        self.assertEqual(result.status, "completed")
        self.assertEqual(len(result.tickets), 2)
        for ticket in result.tickets:
            self.assertEqual(ticket.min_input_tokens, 100)
            self.assertEqual(ticket.max_input_tokens, 300)
            self.assertEqual(ticket.mean_input_tokens, 200)
            self.assertEqual(ticket.total_tokens, 5000)
            self.assertEqual(ticket.llm_calls, 2)
            self.assertEqual(ticket.context_resets, 0)
        self.assertEqual(result.min_input_tokens, 100)
        self.assertEqual(result.max_input_tokens, 300)
        self.assertEqual(result.mean_input_tokens, 200)
        self.assertEqual(result.total_tokens, 10_000)
        self.assertEqual(result.total_llm_calls, 4)
        self.assertEqual(result.context_resets, 0)

    async def test_setup_and_check_commands_flow_from_repo_config(self) -> None:
        repo_config = """\
setup:
  backend:
    - cargo fetch
checks:
  backend:
    - cargo fmt --check
"""
        backend = FakeBackend(repo_config_text=repo_config)
        result = await self._run_workflow(
            backend,
            "wf-repo-config-commands",
            signal_after_start=lambda h: h.signal("tickets_approved"),
        )
        self.assertEqual(result.status, "completed")
        self.assertTrue(len(backend.run_setup_commands) > 0)
        for commands in backend.run_setup_commands:
            self.assertEqual(commands, ("cargo fetch",))
        for commands in backend.run_check_commands:
            self.assertEqual(commands, ("cargo fmt --check",))

    async def test_remaining_budget_passed_to_agent_run(self) -> None:
        backend = FakeBackend(cost=0.1)
        result = await self._run_workflow(
            backend,
            "wf-remaining-budget",
            cap_eur=10.0,
            ticket_cap_eur=0.6,
            signal_after_start=lambda h: h.signal("tickets_approved"),
        )
        self.assertEqual(result.status, "completed")
        self.assertTrue(len(backend.run_budgets) > 0)
        first_budget = backend.run_budgets[0]
        assert first_budget is not None
        self.assertAlmostEqual(first_budget, 0.6)

    async def test_sync_conflict_still_completes(self) -> None:
        """A conflicting spec branch must not abort the run; it logs and continues."""
        backend = FakeBackend(sync_status="conflict")
        result = await self._run_workflow(
            backend, "wf-sync-conflict", signal_after_start=lambda h: h.signal("tickets_approved")
        )
        self.assertEqual(result.status, "completed")
        self.assertIn("sync_branch:spec/001:main", backend.calls)

    async def test_resume_skips_integrated_tickets(self) -> None:
        backend = FakeBackend(integrated={"T1", "T2", "T3"}, tickets_md=TICKETS_MD_7)
        result = await self._run_workflow(
            backend, "wf-resume", signal_after_start=lambda h: h.signal("tickets_approved")
        )
        self.assertEqual(result.status, "completed")
        model_calls = [c for c in backend.calls if c.startswith("run_ticket:")]
        self.assertEqual(sorted(c.split(":")[1] for c in model_calls), ["T4", "T5", "T6", "T7"])
        self.assertEqual([t.ticket_id for t in result.tickets], ["T4", "T5", "T6", "T7"])

    async def test_reads_approved_tickets_from_spec_branch(self) -> None:
        backend = FakeBackend()

        result = await self._run_workflow(
            backend,
            "wf-read-tickets",
            signal_after_start=lambda h: h.signal("tickets_approved"),
        )

        self.assertEqual(result.status, "completed")
        self.assertIn("read_tickets:main", backend.calls)
        self.assertNotIn("draft_tickets", backend.calls)
        self.assertNotIn("write_spec_file:tickets.md", backend.calls)

    async def test_max_tickets_pauses_after_one_new_integration(self) -> None:
        backend = FakeBackend(integrated={"T1", "T2", "T3"}, tickets_md=TICKETS_MD_7)

        result = await self._run_workflow(
            backend,
            "wf-max-one",
            max_tickets=1,
            signal_after_start=lambda h: h.signal("tickets_approved"),
        )

        self.assertEqual(result.status, "paused_max_tickets")
        self.assertEqual([ticket.ticket_id for ticket in result.tickets], ["T4"])
        model_calls = [call for call in backend.calls if call.startswith("run_ticket:")]
        self.assertEqual(model_calls, ["run_ticket:T4:a1"])
        self.assertTrue(result.pr_url.startswith("https://"))
        self.assertIn("open_pr:spec/001:create=True", backend.calls)
        self.assertIn("paused_max_tickets", backend.pr_bodies["spec/001"])
        body = backend.pr_bodies["spec/001"]
        for ticket_id in ("T1", "T2", "T3", "T4"):
            self.assertIn(f"- {ticket_id}: integrated", body)
        self.assertNotIn("- T5: integrated", body)
        self.assertIn("Total recorded cost: EUR 0.1000", body)

    async def test_max_tickets_pauses_after_two_new_integrations(self) -> None:
        backend = FakeBackend(integrated={"T1", "T2", "T3"}, tickets_md=TICKETS_MD_7)

        result = await self._run_workflow(
            backend,
            "wf-max-two",
            max_tickets=2,
            signal_after_start=lambda h: h.signal("tickets_approved"),
        )

        self.assertEqual(result.status, "paused_max_tickets")
        self.assertEqual([ticket.ticket_id for ticket in result.tickets], ["T4", "T5"])
        model_calls = [call for call in backend.calls if call.startswith("run_ticket:")]
        self.assertEqual(model_calls, ["run_ticket:T4:a1", "run_ticket:T5:a1"])
        self.assertNotIn("run_ticket:T6:a1", backend.calls)

    async def test_frontend_is_required_from_t6(self) -> None:
        backend = FakeBackend(
            integrated={"T1", "T2", "T3", "T4", "T5"},
            tickets_md=TICKETS_MD_7,
            runs_plan=[
                [
                    CheckRun(name="backend", status="completed", conclusion="success", id=1),
                    CheckRun(name="frontend", status="completed", conclusion="failure", id=2),
                ]
            ],
        )
        result = await self._run_workflow(
            backend, "wf-t6-frontend", signal_after_start=lambda h: h.signal("tickets_approved")
        )
        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.tickets[0].ticket_id, "T6")
        self.assertEqual(result.tickets[0].attempts, 3)

    async def test_ci_pending_recovers_without_using_attempt(self) -> None:
        backend = FakeBackend(check_plan=["pending", "green"])
        result = await self._run_workflow(
            backend, "wf-ci-recovery", signal_after_start=lambda h: h.signal("tickets_approved")
        )
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.tickets[0].attempts, 1)
        self.assertEqual(backend.calls.count("run_ticket:T1:a1"), 1)

    async def test_ci_pending_beyond_retry_limit_never_pauses(self) -> None:
        backend = FakeBackend(check_plan=["pending"] * 7 + ["green"])

        async def signals(handle: Any) -> None:
            await handle.signal("tickets_approved")
            await asyncio.sleep(0.2)
            await handle.signal("resume")

        result = await self._run_workflow(
            backend,
            "wf-ci-pending-timer",
            infra_backoff_base_seconds=0,
            signal_after_start=signals,
        )

        self.assertEqual(result.status, "completed")
        self.assertEqual(backend.calls.count("poll_checks:pending"), 7)
        self.assertNotIn("infra retry", result.tickets[0].report)
        self.assertEqual(result.tickets[0].attempts, 1)

    async def test_configured_ci_timeout_is_infra_and_preserves_attempt(self) -> None:
        backend = FakeBackend(check_plan=["pending", "green"])

        result = await self._run_workflow(
            backend,
            "wf-ci-timeout-config",
            infra_backoff_base_seconds=0,
            ci_timeout_seconds=1,
            signal_after_start=lambda h: h.signal("tickets_approved"),
        )

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.tickets[0].attempts, 1)
        self.assertIn("CI timeout", result.tickets[0].report)
        self.assertEqual(backend.calls.count("run_ticket:T1:a1"), 1)

    async def test_ci_missing_recovers_without_using_attempt(self) -> None:
        backend = FakeBackend(check_plan=["missing", "green"])
        result = await self._run_workflow(
            backend,
            "wf-missing-recovery",
            signal_after_start=lambda h: h.signal("tickets_approved"),
        )
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.tickets[0].attempts, 1)
        self.assertEqual(backend.calls.count("run_ticket:T1:a1"), 1)

    async def test_open_pr_idempotent_across_runs(self) -> None:
        backend = FakeBackend()
        r1 = await self._run_workflow(
            backend, "wf-pr-1", signal_after_start=lambda h: h.signal("tickets_approved")
        )
        r2 = await self._run_workflow(
            backend, "wf-pr-2", signal_after_start=lambda h: h.signal("tickets_approved")
        )
        self.assertEqual(r1.pr_url, r2.pr_url)
        self.assertEqual(len(backend.prs), 1)
        self.assertIn("Total recorded cost: EUR 0.4000", backend.pr_bodies["spec/001"])


if __name__ == "__main__":
    unittest.main()
