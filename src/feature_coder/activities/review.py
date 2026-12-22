"""AI review activities: per-ticket judge, spec-level review, approver."""

from __future__ import annotations

from datetime import timedelta

from ..models import JudgeResult, Spec, Ticket
from .heartbeat import heartbeat_activity


@heartbeat_activity(start_to_close_timeout=timedelta(minutes=10))
async def judge_ticket(
    spec: Spec,
    ticket: Ticket,
    spec_branch: str,
    ticket_branch: str,
    ci_log: str,
    agent_report: str,
    spent_before_eur: float = 0.0,
) -> JudgeResult:
    from .. import gitio
    from ..costing import UsageReporter
    from ..review import JUDGE_MODEL
    from .heartbeat import emit_heartbeat

    reporter: UsageReporter

    def publish(snapshot: object) -> None:
        del snapshot
        emit_heartbeat(reporter.details())

    reporter = UsageReporter(
        JUDGE_MODEL,
        spent_before_eur=spent_before_eur,
        on_report=publish,
    )
    return await gitio.run_judge(
        spec,
        ticket,
        spec_branch,
        ticket_branch,
        ci_log,
        agent_report,
        usage_reporter=reporter,
    )
