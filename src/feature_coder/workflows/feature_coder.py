"""The feature-coder workflow: spec in, PR out.

Deterministic orchestration: every side effect is an activity; decisions come
from decisions.py (pure). Signals: `tickets_approved` and `answers`.
"""

from __future__ import annotations

from datetime import timedelta

import mistralai.workflows as workflows
from typing_extensions import TypedDict

from .. import decisions, parsing
from ..activities import (
    commit_sha,
    draft_tickets,
    ensure_branch_activity,
    fast_forward_activity,
    load_spec,
    open_pr_activity,
    poll_checks,
    protected_check,
    run_ticket,
    ticket_integrated,
    write_spec_file,
)
from ..constants import BASE_BRANCH
from ..models import (
    AgentRunResult,
    CheckRun,
    CheckStatus,
    Spec,
    SpecRunResult,
    Ticket,
    TicketResult,
)


class TicketOutcome(TypedDict):
    status: str
    cost: float
    ticket_result: TicketResult


@workflows.workflow.define(name="feature_coder", execution_timeout=timedelta(days=7))
class FeatureCoderWorkflow:
    def __init__(self) -> None:
        self._tickets_approved = False
        self._answers: str | None = None

    @workflows.workflow.signal(name="tickets_approved")
    async def on_tickets_approved(self) -> None:
        self._tickets_approved = True

    @workflows.workflow.signal(name="answers")
    async def on_answers(self, answers: str) -> None:
        self._answers = answers

    @workflows.workflow.entrypoint
    async def run(self, spec_id: str, cap_eur: float = decisions.DEFAULT_CAP_EUR) -> SpecRunResult:
        result = SpecRunResult(spec_id=spec_id, status="completed")
        spec = await load_spec(spec_id)
        spec_branch = f"spec/{spec_id}"
        await ensure_branch_activity(BASE_BRANCH, spec_branch)

        tickets_md = await draft_tickets(spec)
        await write_spec_file(spec_id, spec_branch, "tickets.md", tickets_md)
        await workflows.workflow.wait_condition(lambda: self._tickets_approved)

        tickets = parsing.parse_tickets(tickets_md)
        decisions.validate_no_cycles(tickets)

        done: set[str] = set()
        for t in tickets:
            if await ticket_integrated(spec_branch, spec_id, t.id):
                done.add(t.id)
        spent = 0.0
        while result.status == "completed":
            if decisions.is_capped(spent, cap_eur):
                result.status = "capped"
                break
            ticket = decisions.ready_ticket(tickets, done)
            if ticket is None:
                break
            outcome: TicketOutcome = await self._run_ticket(
                spec, ticket, spec_branch, cap_eur, spent
            )
            spent += outcome["cost"]
            result.tickets.append(outcome["ticket_result"])
            if outcome["status"] != "green":
                result.status = outcome["status"]
                break
            done.add(ticket.id)

        if result.status == "completed":
            title = f"[{spec_id}] {spec.title}"
            body = self._pr_body(result)
            result.pr_url = await open_pr_activity(spec_branch, BASE_BRANCH, title, body)
        result.total_cost_eur = spent
        return result

    async def _run_ticket(
        self,
        spec: Spec,
        ticket: Ticket,
        spec_branch: str,
        cap_eur: float,
        spent_so_far: float,
    ) -> TicketOutcome:
        attempts = 0
        fix_report = ""
        cost = 0.0
        while attempts < decisions.MAX_ATTEMPTS:
            if decisions.is_capped(spent_so_far + cost, cap_eur):
                return TicketOutcome(
                    status="capped",
                    cost=cost,
                    ticket_result=TicketResult(
                        ticket_id=ticket.id,
                        status="blocked",
                        attempts=attempts,
                        commit_sha="",
                        report="cost cap reached",
                        cost_eur=cost,
                    ),
                )
            attempts += 1
            branch = f"ticket/{spec.spec_id}-{ticket.id}-a{attempts}"
            await ensure_branch_activity(spec_branch, branch)
            run: AgentRunResult = await run_ticket(spec, ticket, branch, attempts, fix_report)
            cost += run.cost_eur
            check = await self._poll_ci(branch, decisions.required_checks(ticket))
            protected_ok = await protected_check(spec_branch, branch)
            ok = check.state == "green" and protected_ok
            if run.questions:
                await write_spec_file(spec.spec_id, spec_branch, "questions.md", run.questions)
                await workflows.workflow.wait_condition(lambda: self._answers is not None)
                fix_report += f"\nHuman answers:\n{self._answers}"
                self._answers = None
            action = decisions.next_action(ok, attempts)
            if action == "next":
                await fast_forward_activity(spec_branch, branch)
                return TicketOutcome(
                    status="green",
                    cost=cost,
                    ticket_result=TicketResult(
                        ticket_id=ticket.id,
                        status="green",
                        attempts=attempts,
                        commit_sha=run.commit_sha,
                        report="\n".join(part for part in (run.report, check.log) if part),
                        cost_eur=cost,
                    ),
                )
            if action == "blocked":
                return TicketOutcome(
                    status="blocked",
                    cost=cost,
                    ticket_result=TicketResult(
                        ticket_id=ticket.id,
                        status="blocked",
                        attempts=attempts,
                        commit_sha=run.commit_sha,
                        report=(
                            f"CI {check.state} "
                            f"({decisions.check_outcome(check.state)}): {check.log}\n" + run.report
                        ),
                        cost_eur=cost,
                    ),
                )
            if check.state == "red":
                fix_report = f"CI failed. Failing job log excerpt:\n{check.log}\n" + run.report
            elif check.state == "timeout":
                fix_report = (
                    f"infra: CI checks timed out after {decisions.CI_TIMEOUT_MINUTES}m\n"
                    + run.report
                )
            else:
                fix_report = run.report
        raise RuntimeError("unreachable")

    async def _poll_ci(self, branch: str, required: tuple[str, ...]) -> CheckStatus:
        """Poll the pushed branch's CI check-runs with a durable timer."""
        sha = await commit_sha(branch)
        deadline = workflows.workflow.now() + timedelta(minutes=decisions.CI_TIMEOUT_MINUTES)
        runs: list[CheckRun] = await poll_checks(sha)
        check = decisions.evaluate_checks(runs, required)
        while check.state in ("pending", "missing") and workflows.workflow.now() < deadline:
            await workflows.workflow.sleep(decisions.CI_POLL_SECONDS)
            runs = await poll_checks(sha)
            check = decisions.evaluate_checks(runs, required)
        if check.state in ("pending", "missing"):
            return CheckStatus(
                state="timeout",
                log=f"no CI verdict within {decisions.CI_TIMEOUT_MINUTES}m (last: {check.state})",
            )
        return check

    def _pr_body(self, result: SpecRunResult) -> str:
        lines = ["## Summary", f"- Spec `{result.spec_id}`, status: {result.status}", ""]
        lines.append("## Tickets")
        for t in result.tickets:
            lines.append(f"- {t.ticket_id}: {t.status} after {t.attempts} attempt(s)")
        lines.append("")
        lines.append(f"Total cost: EUR {result.total_cost_eur:.4f}")
        return "\n".join(lines)
