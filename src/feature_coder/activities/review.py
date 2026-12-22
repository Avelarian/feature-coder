"""AI review activities: per-ticket judge, spec-level review, approver."""

from __future__ import annotations

from datetime import timedelta

from ..models import JudgeResult, ReviewAxisResult, Spec, Ticket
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


@heartbeat_activity(start_to_close_timeout=timedelta(minutes=10))
async def review_axis(
    axis: str,
    spec: Spec,
    tickets_md: str,
    agents_md: str,
    spec_branch: str,
    verify_log: str,
    spent_before_eur: float = 0.0,
) -> ReviewAxisResult:
    from .. import gitio
    from ..costing import UsageReporter
    from ..review import REVIEW_MODEL
    from .heartbeat import emit_heartbeat

    reporter: UsageReporter

    def publish(snapshot: object) -> None:
        del snapshot
        emit_heartbeat(reporter.details())

    reporter = UsageReporter(
        REVIEW_MODEL,
        spent_before_eur=spent_before_eur,
        on_report=publish,
    )
    return await gitio.run_review_axis(
        axis=axis,
        spec=spec,
        tickets_md=tickets_md,
        agents_md=agents_md,
        spec_branch=spec_branch,
        verify_log=verify_log,
        usage_reporter=reporter,
    )


@heartbeat_activity(start_to_close_timeout=timedelta(minutes=2))
async def post_pr_comment_activity(pr_url: str, body: str) -> None:
    from .. import gitio

    await gitio.post_pr_comment(pr_url, body)
