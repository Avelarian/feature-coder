"""Coding activity: run the coder agent in a sandbox for one ticket attempt."""

from __future__ import annotations

from datetime import timedelta

import mistralai.workflows as workflows

from ..models import AgentRunResult, Spec, Ticket


@workflows.activity(start_to_close_timeout=timedelta(hours=2), retry_policy_max_attempts=5)
async def run_ticket(
    spec: Spec, ticket: Ticket, branch: str, attempt: int, fix_report: str
) -> AgentRunResult:
    from .. import gitio

    return await gitio.run_agent_in_sandbox(spec, ticket, branch, attempt, fix_report)
