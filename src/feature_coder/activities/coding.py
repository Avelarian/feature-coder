"""Coding activity: run the coder agent in a sandbox for one ticket attempt."""

from __future__ import annotations

from datetime import timedelta

from .. import decisions
from ..models import AgentRunResult, Spec, Ticket
from .heartbeat import heartbeat_activity


@heartbeat_activity(start_to_close_timeout=timedelta(minutes=decisions.TICKET_TIMEOUT_MINUTES))
async def run_ticket(
    spec: Spec,
    ticket: Ticket,
    branch: str,
    attempt: int,
    fix_report: str,
    idempotency_generation: int = 0,
) -> AgentRunResult:
    from .. import gitio

    return await gitio.run_agent_in_sandbox(
        spec,
        ticket,
        branch,
        attempt,
        fix_report,
        idempotency_generation,
    )
