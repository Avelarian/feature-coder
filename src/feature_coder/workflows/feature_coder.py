"""The feature-coder workflow: spec in, PR out.

Deterministic orchestration: every side effect is an activity; decisions come
from decisions.py (pure). Signals: `tickets_approved`, `answers`, and `resume`.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any, TypeVar

import mistralai.workflows as workflows
from typing_extensions import TypedDict

from .. import decisions, parsing
from ..activities import (
    approve_and_merge_activity,
    check_github_token_activity,
    commit_sha,
    create_issue_activity,
    ensure_branch_activity,
    fast_forward_activity,
    get_pr_base_branch_activity,
    get_pr_head_branch_activity,
    judge_ticket,
    load_repo_config_activity,
    load_spec,
    open_pr_activity,
    poll_checks,
    post_pr_comment_activity,
    protected_check,
    read_text_activity,
    read_tickets,
    review_axis,
    review_tickets_activity,
    run_ticket,
    split_ticket_activity,
    sync_branch_activity,
    ticket_integrated,
    verify_static,
    write_file_changes_activity,
    write_spec_file,
)
from ..constants import BASE_BRANCH, TARGET_REPO
from ..diff_policy import check_diff_policy
from ..errors import heartbeat_attempt_cost, is_infra_error, root_error
from ..file_changes import check_required_files, validate_file_changes
from ..human_triggers import check_human_triggers
from ..models import (
    AgentRunResult,
    CheckStatus,
    DangerRating,
    Finding,
    JudgeResult,
    ReviewAxisResult,
    Spec,
    SpecPrUpdate,
    SpecRunResult,
    Ticket,
    TicketResult,
    TicketSplitResult,
    UsageAccumulator,
    VerifyResult,
    project_for_ticket,
)
from ..repo_config import RepoConfig, default_repo_config, parse_repo_config

T = TypeVar("T")
logger = logging.getLogger(__name__)

_TOO_LARGE_SIGNALS = (
    "too much work",
    "too large",
    "too big",
    "remaining work",
    "much remains",
    "still need to",
    "haven't finished",
    "not finished",
    "could not complete",
    "ran out of",
    "iteration limit",
    "turn budget",
)


def _report_signals_too_large(report: str) -> bool:
    """Heuristic: does the agent report indicate the ticket is too large?"""
    lower = report.lower()
    return any(signal in lower for signal in _TOO_LARGE_SIGNALS)


class TicketOutcome(TypedDict):
    status: str
    cost: float
    ticket_result: TicketResult


class _CostCapReached(Exception):
    pass


@workflows.workflow.define(name="feature_coder", execution_timeout=timedelta(days=7))
class FeatureCoderWorkflow:
    def __init__(self) -> None:
        self._tickets_approved = False
        self._answers: str | None = None
        self._resume_requested = False
        self._status = "running"
        self._infra_backoff_base_seconds = decisions.INFRA_BACKOFF_BASE_SECONDS
        self._ci_timeout_seconds = decisions.CI_TIMEOUT_SECONDS
        self._max_diff_lines = decisions.DEFAULT_MAX_DIFF_LINES
        self._max_diff_files = decisions.DEFAULT_MAX_DIFF_FILES
        self._auto_merge = False
        self._consecutive_infra = 0
        self._ticket_deadline: datetime | None = None
        self._infra_notes: list[str] = []
        self._human_triggers: list[str] = []
        self._repo_config: RepoConfig = default_repo_config()
        self._split_tickets: set[str] = set()
        self._pending_split: tuple[str, TicketSplitResult] | None = None

    @workflows.workflow.signal(name="tickets_approved")
    async def on_tickets_approved(self) -> None:
        self._tickets_approved = True

    @workflows.workflow.signal(name="answers")
    async def on_answers(self, answers: str) -> None:
        self._answers = answers

    @workflows.workflow.signal(name="resume")
    async def on_resume(self) -> None:
        self._resume_requested = True

    @workflows.workflow.query(name="get_status")
    def get_status(self) -> str:
        return self._status

    @workflows.workflow.entrypoint
    async def run(
        self,
        spec_id: str,
        cap_eur: float | None = None,
        infra_backoff_base_seconds: int = decisions.INFRA_BACKOFF_BASE_SECONDS,
        max_tickets: int | None = None,
        ci_timeout_seconds: int = decisions.CI_TIMEOUT_SECONDS,
        max_diff_lines: int = decisions.DEFAULT_MAX_DIFF_LINES,
        max_diff_files: int = decisions.DEFAULT_MAX_DIFF_FILES,
        auto_merge: bool = False,
        calibration_pr: int | None = None,
        auto_approve_tickets: bool = True,
        ticket_cap_eur: float = decisions.DEFAULT_TICKET_CAP_EUR,
    ) -> SpecRunResult:
        decisions.validate_max_tickets(max_tickets)
        decisions.validate_ci_timeout_seconds(ci_timeout_seconds)
        if calibration_pr is not None:
            calibration_cap = cap_eur if cap_eur is not None else decisions.DEFAULT_CAP_EUR
            return await self._run_calibration(spec_id, calibration_pr, calibration_cap)
        result = SpecRunResult(spec_id=spec_id, status="completed")
        self._status = "running"
        self._infra_backoff_base_seconds = infra_backoff_base_seconds
        self._ci_timeout_seconds = ci_timeout_seconds
        self._max_diff_lines = max_diff_lines
        self._max_diff_files = max_diff_files
        self._auto_merge = auto_merge
        await self._call(check_github_token_activity)
        spec = await self._call(load_spec, spec_id)
        spec_branch = f"spec/{spec_id}"
        await self._call(ensure_branch_activity, BASE_BRANCH, spec_branch)
        sync_status = await self._call(sync_branch_activity, spec_branch, BASE_BRANCH)
        if sync_status == "conflict":
            logger.warning(
                "spec branch %s has conflicts with %s; leaving as-is "
                "(the final PR may need manual resolution)",
                spec_branch,
                BASE_BRANCH,
            )

        repo_config_text = await self._call(load_repo_config_activity, spec_branch)
        if repo_config_text.strip():
            self._repo_config = parse_repo_config(repo_config_text)
        else:
            self._repo_config = default_repo_config()

        tickets_md = await self._call(read_tickets, spec.spec_id, BASE_BRANCH)

        if auto_approve_tickets:
            ticket_review = await self._call(
                review_tickets_activity,
                spec,
                tickets_md,
                0.0,
            )
            if not ticket_review.approved:
                await self._call(
                    write_spec_file,
                    spec.spec_id,
                    spec_branch,
                    "ticket_review.md",
                    f"# Ticket Review: REJECTED\n\n{ticket_review.feedback}",
                )
                result.status = "tickets_rejected"
                self._status = result.status
                self._ticket_deadline = None
                return result
        else:
            await workflows.workflow.wait_condition(lambda: self._tickets_approved)

        tickets = parsing.parse_tickets(tickets_md)
        decisions.validate_no_cycles(tickets)

        if cap_eur is None:
            cap_eur = decisions.default_run_cap_eur(len(tickets), ticket_cap_eur)

        done: set[str] = set()
        for candidate in tickets:
            if await self._call(ticket_integrated, spec_branch, spec.spec_id, candidate.id):
                done.add(candidate.id)
        spent = 0.0
        integrated_this_run = 0
        while result.status == "completed":
            ticket = decisions.ready_ticket(tickets, done)
            if ticket is None:
                break
            if decisions.is_capped(spent, cap_eur):
                result.status = "capped"
                break
            outcome: TicketOutcome = await self._run_ticket(
                spec, ticket, spec_branch, cap_eur, spent, ticket_cap_eur
            )
            spent += outcome["cost"]
            if outcome["status"] == "split" and self._pending_split is not None:
                original_id, split_result = self._pending_split
                self._pending_split = None
                new_tickets, split_error = decisions.apply_split(
                    tickets,
                    original_id,
                    split_result.sub_tickets,
                    self._split_tickets - {original_id},
                )
                if split_error:
                    result.status = "blocked"
                    result.tickets.append(
                        replace(
                            outcome["ticket_result"],
                            status="blocked",
                            attempts=1,
                            commit_sha="",
                            report=f"Split failed: {split_error}",
                        )
                    )
                    break
                tickets = new_tickets
                decisions.validate_no_cycles(tickets)
                # Persist the split tickets to the spec branch for crash recovery
                updated_md = parsing.render_tickets_md(spec.spec_id, tickets)
                await self._call(
                    write_spec_file,
                    spec.spec_id,
                    spec_branch,
                    "tickets.md",
                    updated_md,
                )
                result.tickets.append(outcome["ticket_result"])
                logger.info(
                    "ticket %s split into %d sub-tickets: %s",
                    original_id,
                    len(split_result.sub_tickets),
                    split_result.reason,
                )
                continue
            result.tickets.append(outcome["ticket_result"])
            if outcome["status"] != "green":
                result.status = outcome["status"]
                break
            done.add(ticket.id)
            integrated_this_run += 1
            if max_tickets is not None and integrated_this_run >= max_tickets:
                result.status = "paused_max_tickets"

        result.total_cost_eur = spent
        result.total_scope_drift_count = sum(len(t.scope_drift) for t in result.tickets)
        calls = [t for t in result.tickets if t.llm_calls > 0]
        if calls:
            result.min_input_tokens = min(t.min_input_tokens for t in calls)
            result.max_input_tokens = max(t.max_input_tokens for t in calls)
            total_calls = sum(t.llm_calls for t in calls)
            result.mean_input_tokens = (
                sum(t.mean_input_tokens * t.llm_calls for t in calls) // total_calls
            )
            result.total_llm_calls = total_calls
        result.total_tokens = sum(t.total_tokens for t in result.tickets)
        result.context_resets = sum(t.context_resets for t in result.tickets)

        verify = VerifyResult(static_ok=True, static_log="", ci_state="", ci_log="")
        if result.status == "completed":
            verify = await self._call(
                verify_static,
                spec_branch,
                BASE_BRANCH,
                self._max_diff_lines,
                self._max_diff_files,
            )
            if not verify.static_ok:
                await self._call(
                    write_spec_file,
                    spec.spec_id,
                    spec_branch,
                    "verify.md",
                    f"# Verify failed\n\n## Static checks\n\n{verify.static_log}",
                )
                result.status = "verify_failed"
                self._status = result.status
                self._ticket_deadline = None
                return result

            spec_sha = await self._call(commit_sha, spec_branch)
            ci = await self._poll_ci(spec_sha, ("backend", "frontend"))
            verify = VerifyResult(
                static_ok=True,
                static_log="",
                ci_state=ci.state,
                ci_log=ci.log,
            )
            if ci.state != "green":
                await self._call(
                    write_spec_file,
                    spec.spec_id,
                    spec_branch,
                    "verify.md",
                    f"# Verify failed\n\n## Static checks\n\nOK\n\n## CI\n\n{ci.state}: {ci.log}",
                )
                result.status = "verify_failed"
                self._status = result.status
                self._ticket_deadline = None
                return result

        execution_id = workflows.get_execution_id()
        if execution_id is None:
            raise RuntimeError("workflow execution ID is unavailable")
        update = SpecPrUpdate(
            spec_id=spec_id,
            status=result.status,
            integrated_ticket_ids=tuple(t.id for t in tickets if t.id in done),
            execution_id=execution_id,
            run_cost_eur=spent,
            create=result.status in ("completed", "paused_max_tickets"),
        )
        title = f"[{spec_id}] {spec.title}"
        result.pr_url = await self._call(open_pr_activity, spec_branch, BASE_BRANCH, title, update)

        if result.pr_url and result.status in ("completed", "paused_max_tickets"):
            agents_md = ""
            try:
                agents_md = await self._call(read_text_activity, "AGENTS.md", spec_branch)
            except Exception:
                pass

            verify_log = (
                f"static: {'OK' if verify.static_ok else verify.static_log}\nci: {verify.ci_state}"
            )
            standards = await self._call(
                review_axis,
                "standards",
                spec,
                tickets_md,
                agents_md,
                spec_branch,
                verify_log,
                spent,
            )
            spent += standards.cost_eur
            spec_review = await self._call(
                review_axis,
                "spec",
                spec,
                tickets_md,
                agents_md,
                spec_branch,
                verify_log,
                spent,
            )
            spent += spec_review.cost_eur
            result.total_cost_eur = spent

            rating = decisions.danger_rating(standards, spec_review, verify)
            comment = _format_review_comment(standards, spec_review, rating)
            await self._call(post_pr_comment_activity, result.pr_url, comment)

            approver = await self._call(
                approve_and_merge_activity,
                spec,
                tickets_md,
                spec_branch,
                result.pr_url,
                standards.summary,
                _format_findings(standards.findings),
                spec_review.summary,
                _format_findings(spec_review.findings),
                rating.level,
                rating.reasons,
                verify.ci_state,
                self._auto_merge,
                spent,
                False,
                None,
                tuple(self._human_triggers),
            )
            spent += approver.cost_eur
            result.total_cost_eur = spent

            if approver.merged:
                result.status = "completed"
            elif not approver.approved:
                result.status = "awaiting_human_merge"

        self._status = result.status
        self._ticket_deadline = None
        return result

    async def _run_calibration(
        self,
        spec_id: str,
        pr_number: int,
        cap_eur: float,
    ) -> SpecRunResult:
        """Read-only calibration: review an existing PR without side effects.

        No comments posted, no merges, no branch writes. Results returned
        as workflow output for comparison with human review.
        """
        result = SpecRunResult(spec_id=spec_id, status="calibrating")
        self._status = "calibrating"
        spent = 0.0

        await self._call(check_github_token_activity)
        spec = await self._call(load_spec, spec_id)

        head_branch = await self._call(get_pr_head_branch_activity, pr_number)
        base_branch = await self._call(get_pr_base_branch_activity, pr_number)
        result.pr_url = f"https://github.com/{TARGET_REPO}/pull/{pr_number}"

        tickets_md = await self._call(read_tickets, spec.spec_id, head_branch)

        agents_md = ""
        try:
            agents_md = await self._call(read_text_activity, "AGENTS.md", head_branch)
        except Exception:
            pass

        verify = await self._call(
            verify_static,
            head_branch,
            base_branch,
            self._max_diff_lines,
            self._max_diff_files,
            pr_number,
        )

        verify_log = (
            f"static: {'OK' if verify.static_ok else verify.static_log}\nci: {verify.ci_state}"
        )

        standards = await self._call(
            review_axis,
            "standards",
            spec,
            tickets_md,
            agents_md,
            head_branch,
            verify_log,
            spent,
            pr_number,
        )
        spent += standards.cost_eur
        if decisions.is_capped(spent, cap_eur):
            result.status = "capped"
            result.total_cost_eur = spent
            self._status = result.status
            return result

        spec_review = await self._call(
            review_axis,
            "spec",
            spec,
            tickets_md,
            agents_md,
            head_branch,
            verify_log,
            spent,
            pr_number,
        )
        spent += spec_review.cost_eur
        if decisions.is_capped(spent, cap_eur):
            result.status = "capped"
            result.total_cost_eur = spent
            self._status = result.status
            return result

        rating = decisions.danger_rating(standards, spec_review, verify)

        error_findings = [
            f
            for f in list(standards.findings) + list(spec_review.findings)
            if f.severity == "error"
        ]
        if error_findings:
            ticket_body = _format_bug_ticket(
                spec_id=spec_id,
                pr_number=pr_number,
                pr_url=result.pr_url,
                standards=standards,
                spec_review=spec_review,
                rating=rating,
            )
            await self._call(
                create_issue_activity,
                f"[AI Review] Priority bugs from spec {spec_id} calibration (PR #{pr_number})",
                ticket_body,
                ["bug", "priority"],
            )

        approver = await self._call(
            approve_and_merge_activity,
            spec,
            tickets_md,
            head_branch,
            result.pr_url,
            standards.summary,
            _format_findings(standards.findings),
            spec_review.summary,
            _format_findings(spec_review.findings),
            rating.level,
            rating.reasons,
            verify.ci_state,
            False,
            spent,
            True,
            pr_number,
        )
        spent += approver.cost_eur

        result.status = "calibrating"
        result.total_cost_eur = spent
        result.calibration_standards_json = _serialize_calibration(standards)
        result.calibration_spec_review_json = _serialize_calibration(spec_review)
        result.calibration_danger_rating_json = _serialize_calibration(rating)
        result.calibration_approver_json = _serialize_calibration(approver)
        self._status = result.status
        return result

    async def _run_ticket(
        self,
        spec: Spec,
        ticket: Ticket,
        spec_branch: str,
        cap_eur: float,
        spent_so_far: float,
        ticket_cap_eur: float,
    ) -> TicketOutcome:
        zone_patterns: tuple[str, ...] = ()
        if ticket.zone:
            zone_patterns = self._repo_config.zone_patterns(ticket.zone)
        deny_patterns = self._repo_config.deny
        project = project_for_ticket(ticket)
        setup_commands = self._repo_config.setup_commands(project)
        check_commands = self._repo_config.check_commands(project)
        self._ticket_deadline = workflows.workflow.now() + timedelta(
            minutes=decisions.TICKET_TIMEOUT_MINUTES
        )
        self._infra_notes = []
        attempts = 0
        fix_report = ""
        cost_state = {"eur": 0.0}
        usage = UsageAccumulator()
        scope_drift: tuple[str, ...] = ()
        while attempts < decisions.MAX_ATTEMPTS:
            if decisions.is_capped(spent_so_far + cost_state["eur"], cap_eur):
                self._ticket_deadline = None
                return TicketOutcome(
                    status="capped",
                    cost=cost_state["eur"],
                    ticket_result=replace(
                        TicketResult(
                            ticket_id=ticket.id,
                            status="blocked",
                            attempts=attempts,
                            commit_sha="",
                            report="cost cap reached",
                            cost_eur=cost_state["eur"],
                            scope_drift=scope_drift,
                        ),
                        **usage.fields(),
                    ),
                )
            if cost_state["eur"] >= ticket_cap_eur:
                self._ticket_deadline = None
                return TicketOutcome(
                    status="capped",
                    cost=cost_state["eur"],
                    ticket_result=replace(
                        TicketResult(
                            ticket_id=ticket.id,
                            status="blocked",
                            attempts=attempts,
                            commit_sha="",
                            report=(
                                f"per-ticket budget of EUR {ticket_cap_eur:.2f} exhausted "
                                f"(spent EUR {cost_state['eur']:.3f})"
                            ),
                            cost_eur=cost_state["eur"],
                            scope_drift=scope_drift,
                        ),
                        **usage.fields(),
                    ),
                )
            requested_attempt = attempts + 1
            requested_branch = f"ticket/{spec.spec_id}-{ticket.id}-a{requested_attempt}"
            prepared = await self._call(
                ensure_branch_activity,
                spec_branch,
                requested_branch,
                before_attempt=self._check_ticket_deadline,
            )
            branch = prepared.name
            attempt = prepared.attempt
            if attempt < requested_attempt:
                raise RuntimeError(
                    f"prepared branch {branch} has attempt {attempt}, "
                    f"expected at least {requested_attempt}"
                )
            if attempt > decisions.MAX_ATTEMPTS:
                self._ticket_deadline = None
                return TicketOutcome(
                    status="blocked",
                    cost=cost_state["eur"],
                    ticket_result=replace(
                        TicketResult(
                            ticket_id=ticket.id,
                            status="blocked",
                            attempts=attempts,
                            commit_sha="",
                            report=(
                                f"prepared branch {branch} exceeds the "
                                f"{decisions.MAX_ATTEMPTS}-attempt limit; no agent run started"
                            ),
                            cost_eur=cost_state["eur"],
                            scope_drift=scope_drift,
                        ),
                        **usage.fields(),
                    ),
                )

            def run_ticket_args(
                generation: int,
                spec: Spec = spec,
                ticket: Ticket = ticket,
                branch: str = branch,
                attempt: int = attempt,
                fix_report: str = fix_report,
            ) -> tuple[Any, ...]:
                remaining_budget = max(0.0, ticket_cap_eur - cost_state["eur"])
                return (
                    spec,
                    ticket,
                    branch,
                    attempt,
                    fix_report,
                    generation,
                    spent_so_far + cost_state["eur"],
                    zone_patterns,
                    deny_patterns,
                    setup_commands,
                    check_commands,
                    remaining_budget,
                )

            def recover_agent_cost(error: BaseException) -> None:
                recovered = heartbeat_attempt_cost(error)
                if recovered is None:
                    return
                cost_state["eur"] += recovered
                if decisions.is_capped(spent_so_far + cost_state["eur"], cap_eur):
                    raise _CostCapReached

            def agent_infra_reason(run: AgentRunResult) -> str | None:
                if not run.infrastructure_error:
                    return None
                cost_state["eur"] += run.cost_eur
                if decisions.is_capped(spent_so_far + cost_state["eur"], cap_eur):
                    raise _CostCapReached
                return f"infra: coder sandbox/tool failure: {run.infrastructure_error}"

            try:
                run: AgentRunResult = await self._call(
                    run_ticket,
                    *run_ticket_args(0),
                    retry_args=run_ticket_args,
                    agent_infra_result=agent_infra_reason,
                    on_infra_error=recover_agent_cost,
                    before_attempt=self._check_ticket_deadline,
                )
            except _CostCapReached:
                self._ticket_deadline = None
                return TicketOutcome(
                    status="capped",
                    cost=cost_state["eur"],
                    ticket_result=replace(
                        TicketResult(
                            ticket_id=ticket.id,
                            status="blocked",
                            attempts=attempts,
                            commit_sha="",
                            report="cost cap reached",
                            cost_eur=cost_state["eur"],
                            scope_drift=scope_drift,
                        ),
                        **usage.fields(),
                    ),
                )
            attempts = attempt
            cost_state["eur"] += run.cost_eur
            usage.add(run)

            if run.stop_reason == "budget_exhausted":
                self._ticket_deadline = None
                return TicketOutcome(
                    status="capped",
                    cost=cost_state["eur"],
                    ticket_result=replace(
                        TicketResult(
                            ticket_id=ticket.id,
                            status="blocked",
                            attempts=attempts,
                            commit_sha="",
                            report=(
                                f"per-ticket budget of EUR {ticket_cap_eur:.2f} exhausted "
                                f"mid-run.\n\n{run.report}"
                            ),
                            cost_eur=cost_state["eur"],
                            scope_drift=scope_drift,
                        ),
                        **usage.fields(),
                    ),
                )

            # Auto-split: detect when a ticket is too large for one session
            split_trigger = run.stop_reason == "iteration_limit" or _report_signals_too_large(
                run.report
            )
            if split_trigger and ticket.id not in self._split_tickets and attempt == 1:
                split_result = await self._call(
                    split_ticket_activity,
                    spec,
                    ticket,
                    run.report,
                    run.stop_reason or "report_signal",
                    spent_so_far + cost_state["eur"],
                    spec_branch,
                )
                cost_state["eur"] += split_result.cost_eur
                if split_result.should_split and split_result.sub_tickets:
                    self._split_tickets.add(ticket.id)
                    self._pending_split = (ticket.id, split_result)
                    self._ticket_deadline = None
                    return TicketOutcome(
                        status="split",
                        cost=cost_state["eur"],
                        ticket_result=replace(
                            TicketResult(
                                ticket_id=ticket.id,
                                status="split",
                                attempts=attempts,
                                commit_sha="",
                                report=(
                                    f"Ticket split into {len(split_result.sub_tickets)} "
                                    f"sub-tickets: {split_result.reason}"
                                ),
                                cost_eur=cost_state["eur"],
                                scope_drift=scope_drift,
                            ),
                            **usage.fields(),
                        ),
                    )
                # Split declined — continue with normal flow (fix mode on next attempt)
                if attempt < decisions.MAX_ATTEMPTS:
                    fix_report = (
                        f"Ticket too large for one session. Split was declined: "
                        f"{split_result.reason}\n\nPrevious report:\n{run.report}"
                    )
                    continue

            # Check requires_new_file deterministically before writing
            missing_required = check_required_files(list(run.changes), ticket.requires_new_file)
            if missing_required:
                fix_report = (
                    f"Required new files not created: {list(missing_required)}\n"
                    f"Your done_when requires these files to be created as new files.\n"
                    f"Create them before finishing.\n\nPrevious report:\n{run.report}"
                )
                continue

            # Compute scope drift (advisory) before writing
            if zone_patterns:
                try:
                    validation = validate_file_changes(
                        list(run.changes),
                        ticket.scope,
                        zone_patterns=zone_patterns,
                        deny_patterns=deny_patterns,
                    )
                    scope_drift = validation.scope_drift
                except Exception:
                    pass

            written_sha = await self._call(
                write_file_changes_activity,
                branch,
                list(run.changes),
                ticket.scope,
                f"feature-coder-write/{spec.spec_id}/{ticket.id}/a{attempt}",
                f"feature-coder: {spec.spec_id} {ticket.id} attempt {attempt}",
                f"Feature-Coder-Ticket: {spec.spec_id}-{ticket.id}",
                zone_patterns,
                deny_patterns,
            )

            # Deterministic diff policy checks (blocking, like a linter)
            policy = check_diff_policy(
                list(run.changes),
                non_ascii_allow_patterns=self._repo_config.non_ascii_allow,
            )
            if not policy.ok:
                violation_lines = "\n".join(
                    f"  - [{v.check}] {v.path}: {v.message}" for v in policy.violations
                )
                fix_report = (
                    f"Diff policy violations (deterministic, blocking):\n{violation_lines}\n\n"
                    f"Previous report:\n{run.report}"
                )
                continue

            # Deterministic human triggers (non-blocking, but prevent auto-merge)
            triggers = check_human_triggers(list(run.changes))
            if triggers.triggered:
                self._human_triggers.extend(triggers.triggers)

            check = await self._poll_ci(written_sha, decisions.required_checks(ticket))
            protected_ok = await self._call(protected_check, spec_branch, written_sha)

            judge_result: JudgeResult | None = None
            if check.state == "green" and protected_ok:
                judge_result = await self._call(
                    judge_ticket,
                    spec,
                    ticket,
                    spec_branch,
                    branch,
                    check.log,
                    run.report,
                    spent_so_far + cost_state["eur"],
                )
                cost_state["eur"] += judge_result.cost_eur
                if decisions.is_capped(spent_so_far + cost_state["eur"], cap_eur):
                    self._ticket_deadline = None
                    return TicketOutcome(
                        status="capped",
                        cost=cost_state["eur"],
                        ticket_result=replace(
                            TicketResult(
                                ticket_id=ticket.id,
                                status="blocked",
                                attempts=attempts,
                                commit_sha=written_sha,
                                report="cost cap reached after judge",
                                cost_eur=cost_state["eur"],
                                scope_drift=scope_drift,
                            ),
                            **usage.fields(),
                        ),
                    )

            ok = (
                check.state == "green"
                and protected_ok
                and (judge_result is None or judge_result.coherent)
            )
            if run.questions:
                await self._call(
                    write_spec_file,
                    spec.spec_id,
                    spec_branch,
                    "questions.md",
                    run.questions,
                )
                self._ticket_deadline = None
                return TicketOutcome(
                    status="questions_raised",
                    cost=cost_state["eur"],
                    ticket_result=replace(
                        TicketResult(
                            ticket_id=ticket.id,
                            status="questions_raised",
                            attempts=attempts,
                            commit_sha=written_sha,
                            report=self._report(
                                "Agent raised spec questions. Workflow ended. "
                                f"Answer specs/{spec.spec_id}/questions.md and re-run.",
                                run.report,
                                run.questions,
                            ),
                            cost_eur=cost_state["eur"],
                            scope_drift=scope_drift,
                        ),
                        **usage.fields(),
                    ),
                )
            action = decisions.next_action(ok, attempts)
            if action == "next":
                divergence = await self._call(
                    fast_forward_activity,
                    spec_branch,
                    branch,
                    written_sha,
                )
                self._ticket_deadline = None
                if divergence is not None:
                    return TicketOutcome(
                        status="integration_diverged",
                        cost=cost_state["eur"],
                        ticket_result=replace(
                            TicketResult(
                                ticket_id=ticket.id,
                                status="integration_diverged",
                                attempts=attempt - 1,
                                commit_sha=written_sha,
                                report=self._report(
                                    f"integration_diverged: target {spec_branch} is "
                                    f"{divergence.target_sha}; source {branch} is "
                                    f"{divergence.source_sha}. The green branch is preserved; "
                                    "automated merging is out of scope.",
                                    divergence.message,
                                    run.report,
                                    check.log,
                                ),
                                cost_eur=cost_state["eur"],
                                scope_drift=scope_drift,
                            ),
                            **usage.fields(),
                        ),
                    )
                return TicketOutcome(
                    status="green",
                    cost=cost_state["eur"],
                    ticket_result=replace(
                        TicketResult(
                            ticket_id=ticket.id,
                            status="green",
                            attempts=attempts,
                            commit_sha=written_sha,
                            report=self._report(run.report, check.log),
                            cost_eur=cost_state["eur"],
                            scope_drift=scope_drift,
                        ),
                        **usage.fields(),
                    ),
                )
            if action == "blocked":
                self._ticket_deadline = None
                return TicketOutcome(
                    status="blocked",
                    cost=cost_state["eur"],
                    ticket_result=replace(
                        TicketResult(
                            ticket_id=ticket.id,
                            status="blocked",
                            attempts=attempts,
                            commit_sha=written_sha,
                            report=self._report(
                                f"CI {check.state} "
                                f"({decisions.check_outcome(check.state)}): {check.log}",
                                run.report,
                            ),
                            cost_eur=cost_state["eur"],
                            scope_drift=scope_drift,
                        ),
                        **usage.fields(),
                    ),
                )
            if check.state == "red":
                fix_report = f"CI failed. Failing job log excerpt:\n{check.log}\n" + run.report
            elif judge_result is not None and not judge_result.coherent:
                fix_report = f"AI judge found incoherence:\n{judge_result.feedback}\n" + run.report
            else:
                fix_report = run.report
        raise RuntimeError("unreachable")

    async def _poll_ci(self, sha: str, required: tuple[str, ...]) -> CheckStatus:
        deadline = workflows.workflow.now() + timedelta(seconds=self._ci_timeout_seconds)
        while True:
            if workflows.workflow.now() >= deadline:
                await self._record_infra("poll_checks TimeoutError: CI timeout")
                deadline = workflows.workflow.now() + timedelta(seconds=self._ci_timeout_seconds)
                continue
            runs = await self._call(
                poll_checks,
                sha,
                reset_infra_on_success=False,
            )
            check = decisions.evaluate_checks(runs, required)
            if check.state in ("green", "red"):
                self._consecutive_infra = 0
                return check
            await workflows.workflow.sleep(decisions.CI_POLL_SECONDS)

    async def _check_ticket_deadline(self, activity_name: str) -> None:
        if self._ticket_deadline is not None and workflows.workflow.now() >= self._ticket_deadline:
            await self._record_infra(
                f"{activity_name} TimeoutError: per-ticket timeout",
                force_pause=True,
            )

    async def _call(  # noqa: UP047
        self,
        activity: Callable[..., Awaitable[T]],
        *args: Any,
        infra_result: Callable[[T], str | None] | None = None,
        retry_args: Callable[[int], tuple[Any, ...]] | None = None,
        agent_infra_result: Callable[[T], str | None] | None = None,
        on_infra_error: Callable[[BaseException], None] | None = None,
        before_attempt: Callable[[str], Awaitable[None]] | None = None,
        reset_infra_on_success: bool = True,
    ) -> T:
        activity_name = getattr(activity, "__name__", type(activity).__name__)
        generation = 0
        while True:
            if before_attempt is not None:
                await before_attempt(activity_name)
            try:
                result = await activity(*args)
            except Exception as error:
                if not is_infra_error(error):
                    raise
                if on_infra_error is not None:
                    on_infra_error(error)
                if retry_args is not None:
                    args = retry_args(generation)
                cause = root_error(error)
                await self._record_infra(f"{activity_name} {type(cause).__name__}: {cause}")
                continue
            agent_reason = agent_infra_result(result) if agent_infra_result is not None else None
            if agent_reason is not None:
                generation += 1
                if retry_args is not None:
                    args = retry_args(generation)
                await self._record_infra(f"{activity_name} agent infrastructure: {agent_reason}")
                continue
            reason = infra_result(result) if infra_result is not None else None
            if reason is None:
                if reset_infra_on_success:
                    self._consecutive_infra = 0
                return result
            if retry_args is not None:
                args = retry_args(generation)
            await self._record_infra(f"{activity_name} infra_result: {reason}")

    async def _record_infra(self, reason: str, force_pause: bool = False) -> None:
        self._consecutive_infra += 1
        pause = force_pause or self._consecutive_infra >= decisions.MAX_CONSECUTIVE_INFRA_FAILURES
        delay = (
            0
            if pause
            else decisions.infra_backoff_seconds(
                self._consecutive_infra,
                self._infra_backoff_base_seconds,
            )
        )
        note = f"retry={self._consecutive_infra} delay={delay}s {reason}"
        self._infra_notes.append(note[:1000])
        self._infra_notes = self._infra_notes[-10:]
        logger.warning("infra retry=%d delay=%ds %s", self._consecutive_infra, delay, reason)
        if pause:
            await self._pause_infra(reason)
            return
        await workflows.workflow.sleep(delay)

    async def _pause_infra(self, reason: str) -> None:
        self._status = "infra_unavailable"
        self._infra_notes.append(f"paused: {reason}"[:1000])
        await workflows.workflow.wait_condition(lambda: self._resume_requested)
        self._resume_requested = False
        self._consecutive_infra = 0
        self._ticket_deadline = workflows.workflow.now() + timedelta(
            minutes=decisions.TICKET_TIMEOUT_MINUTES
        )
        self._status = "running"

    def _report(self, *parts: str) -> str:
        notes = "\n".join(self._infra_notes)
        return "\n".join(part for part in (*parts, notes) if part)


def _format_review_comment(
    standards: ReviewAxisResult,
    spec_review: ReviewAxisResult,
    rating: DangerRating,
) -> str:
    """Format review results as a PR comment."""
    lines = [
        "## AI Review",
        "",
        f"**Danger rating: {rating.level}** — {rating.reasons}",
        "",
        "### Standards axis",
        f"{standards.summary}",
        "",
    ]
    for f in standards.findings:
        lines.append(f"- **{f.severity}** `{f.file}:{f.line}` — {f.message}")
    if not standards.findings:
        lines.append("No findings.")

    lines.extend(["", "### Spec axis", f"{spec_review.summary}", ""])
    for f in spec_review.findings:
        lines.append(f"- **{f.severity}** `{f.file}:{f.line}` — {f.message}")
    if not spec_review.findings:
        lines.append("No findings.")

    return "\n".join(lines)


def _format_findings(findings: tuple[Finding, ...]) -> str:
    """Format findings as a compact string for the approver prompt."""
    if not findings:
        return "No findings."
    return "\n".join(f"- {f.severity}: {f.file}:{f.line} — {f.message}" for f in findings)


def _serialize_calibration(obj: Any) -> str:
    """Serialize a calibration result object to JSON for workflow output."""
    import dataclasses
    import json

    return json.dumps(dataclasses.asdict(obj))


def _format_bug_ticket(
    *,
    spec_id: str,
    pr_number: int,
    pr_url: str,
    standards: ReviewAxisResult,
    spec_review: ReviewAxisResult,
    rating: DangerRating,
) -> str:
    """Format error-severity findings as a priority bug ticket body."""
    lines = [
        f"Auto-generated from AI calibration review of PR #{pr_number} (spec {spec_id}).",
        f"PR: {pr_url}",
        f"Danger rating: {rating.level} — {rating.reasons}",
        "",
        "## Error-severity findings",
        "",
    ]
    all_findings = list(standards.findings) + list(spec_review.findings)
    for f in all_findings:
        if f.severity == "error":
            lines.append(f"### `{f.file}:{f.line}`")
            lines.append(f"{f.message}")
            lines.append("")
    lines.extend(
        [
            "## Full review summaries",
            "",
            f"**Standards:** {standards.summary}",
            "",
            f"**Spec:** {spec_review.summary}",
        ]
    )
    return "\n".join(lines)
