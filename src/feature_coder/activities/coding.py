"""Coding activity: run the coder agent in a sandbox for one ticket attempt."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import mistralai.workflows as workflows

from .. import decisions
from ..costing import UsageReporter, UsageSnapshot
from ..models import AgentRunResult, Spec, Ticket
from .heartbeat import emit_heartbeat, heartbeat_await


@workflows.activity(
    start_to_close_timeout=timedelta(minutes=decisions.TICKET_TIMEOUT_MINUTES),
    heartbeat_timeout=timedelta(seconds=decisions.HEARTBEAT_TIMEOUT_SECONDS),
    retry_policy_max_attempts=1,
)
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
    from .. import gitio
    from ..agent import CODER_MODEL

    reporter: UsageReporter

    def publish(snapshot: UsageSnapshot) -> None:
        del snapshot
        emit_heartbeat(reporter.details())

    reporter = UsageReporter(
        CODER_MODEL,
        spent_before_eur=spent_before_eur,
        on_report=publish,
    )
    result = await heartbeat_await(
        gitio.run_agent_in_sandbox(
            spec,
            ticket,
            branch,
            attempt,
            fix_report,
            idempotency_generation,
            usage_reporter=reporter,
            zone_patterns=zone_patterns,
            deny_patterns=deny_patterns,
            setup_commands=setup_commands,
            check_commands=check_commands,
            budget_eur=budget_eur,
        ),
        reporter.details,
    )
    snapshot = reporter.snapshot()
    return replace(
        result,
        min_input_tokens=snapshot.min_input_tokens,
        max_input_tokens=snapshot.max_input_tokens,
        mean_input_tokens=snapshot.mean_input_tokens,
        total_tokens=snapshot.total_tokens,
        llm_calls=snapshot.llm_calls,
    )
