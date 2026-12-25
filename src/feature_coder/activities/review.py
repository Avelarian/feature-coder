"""AI review activities: per-ticket judge, spec-level review, approver."""

from __future__ import annotations

from datetime import timedelta

from ..models import (
    ApproverResult,
    JudgeResult,
    ReviewAxisResult,
    Spec,
    Ticket,
    TicketReviewResult,
    TicketSplitResult,
)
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
    pr_number: int | None = None,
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
        pr_number=pr_number,
    )


@heartbeat_activity(start_to_close_timeout=timedelta(minutes=2))
async def post_pr_comment_activity(pr_url: str, body: str) -> None:
    from .. import gitio

    await gitio.post_pr_comment(pr_url, body)


@heartbeat_activity(start_to_close_timeout=timedelta(minutes=2))
async def create_issue_activity(
    title: str,
    body: str,
    labels: list[str] | None = None,
) -> str:
    from .. import gitio

    return await gitio.create_issue(title, body, labels)


@heartbeat_activity(start_to_close_timeout=timedelta(minutes=5))
async def review_tickets_activity(
    spec: Spec,
    tickets_md: str,
    spent_before_eur: float = 0.0,
) -> TicketReviewResult:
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
    return await gitio.run_ticket_review(
        spec=spec,
        tickets_md=tickets_md,
        usage_reporter=reporter,
    )


@heartbeat_activity(start_to_close_timeout=timedelta(minutes=10))
async def split_ticket_activity(
    spec: Spec,
    ticket: Ticket,
    agent_report: str,
    stop_reason: str,
    spent_before_eur: float = 0.0,
    branch: str = "",
) -> TicketSplitResult:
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
    conventions = ""
    if branch:
        conventions = await gitio.read_text_or_empty("AGENTS.md", branch)
    return await gitio.run_split(
        spec,
        ticket,
        agent_report,
        stop_reason,
        usage_reporter=reporter,
        conventions=conventions,
    )


@heartbeat_activity(start_to_close_timeout=timedelta(minutes=10))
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
    from .. import gitio
    from ..costing import UsageReporter
    from ..review import APPROVER_MODEL
    from .heartbeat import emit_heartbeat

    reporter: UsageReporter

    def publish(snapshot: object) -> None:
        del snapshot
        emit_heartbeat(reporter.details())

    reporter = UsageReporter(
        APPROVER_MODEL,
        spent_before_eur=spent_before_eur,
        on_report=publish,
    )
    result = await gitio.run_approver(
        spec=spec,
        tickets_md=tickets_md,
        spec_branch=spec_branch,
        standards_summary=standards_summary,
        standards_findings=standards_findings,
        spec_summary=spec_summary,
        spec_findings=spec_findings,
        danger_level=danger_level,
        danger_reasons=danger_reasons,
        ci_state=ci_state,
        auto_merge=auto_merge,
        usage_reporter=reporter,
        pr_number=pr_number,
    )

    if read_only:
        return ApproverResult(
            approved=result.approved,
            merged=False,
            comments=result.comments,
            cost_eur=result.cost_eur,
        )

    # Audit: log the merge decision with all gate results
    import logging

    audit_logger = logging.getLogger("feature_coder.audit")
    audit_logger.info(
        "merge_decision pr=%s danger=%s ci=%s triggers=%s auto_merge=%s approved=%s",
        pr_url,
        danger_level,
        ci_state,
        list(human_triggers),
        auto_merge,
        result.approved,
    )

    merged = False
    # Human triggers block auto-merge regardless of AI approval
    if human_triggers:
        audit_logger.info("merge_blocked reason=human_triggers triggers=%s", list(human_triggers))
        return ApproverResult(
            approved=result.approved,
            merged=False,
            comments=(
                f"{result.comments}\n\n"
                f"**Needs human review** — deterministic triggers matched:\n"
                + "\n".join(f"- `{t}`" for t in human_triggers)
            ),
            cost_eur=result.cost_eur,
        )

    if result.approved and auto_merge and danger_level == "low" and ci_state == "green":
        await gitio.approve_pr(pr_url, result.comments)
        await gitio.merge_pr(pr_url)
        merged = True
    elif result.approved:
        await gitio.approve_pr(pr_url, result.comments)
    elif result.comments:
        await gitio.post_pr_comment(pr_url, f"**Approver:** {result.comments}")

    return ApproverResult(
        approved=result.approved,
        merged=merged,
        comments=result.comments,
        cost_eur=result.cost_eur,
    )
