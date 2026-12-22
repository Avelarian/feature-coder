"""AI review: judge agent for per-ticket coherence checks.

The judge is a single LLM call with structured output — no sandbox, no tools,
no agent loop. It evaluates whether a ticket's diff is coherent with the
ticket scope and spec direction.
"""

from __future__ import annotations

import os
from collections.abc import Callable

from mistralai import agents

from .agent_hooks import (
    SessionTracker,
    SessionTrackerHook,
    ToolCallTracker,
    ToolLoggingHook,
    UsageMeterHook,
)
from .costing import UsageSnapshot, price_for_model

JUDGE_MODEL = os.environ.get("JUDGE_MODEL", os.environ.get("CODER_MODEL", "mistral-large-4-0"))

JUDGE_INSTRUCTIONS = """You are the coherence judge of the feature-coder chain.
You review a ticket's code changes and decide whether they are coherent with
the ticket's scope and the spec's direction.

You do NOT run code, do NOT check if tests pass (CI already did that), and do
NOT review code style (that is a separate review). You answer one question:
does this diff actually solve the ticket, respect its scope, and align with
the spec?

Be rigorous but fair. Minor style issues are not incoherence. Missing
acceptance criteria, scope violations, or solving a different problem than
the ticket describes ARE incoherence.

Return your verdict as structured output.
"""


def build_judge_agent(
    *,
    usage_reporter: Callable[[UsageSnapshot], None] | None = None,
    session_tracker: SessionTracker | None = None,
) -> agents.Agent:
    price_for_model(JUDGE_MODEL)
    tracker = session_tracker or SessionTracker()

    def _ignore(snapshot: UsageSnapshot) -> None:
        del snapshot

    return agents.Agent(
        model=JUDGE_MODEL,
        name="feature-coder-judge",
        instructions=JUDGE_INSTRUCTIONS,
        max_iterations=1,
        hooks=[
            UsageMeterHook(
                model=JUDGE_MODEL,
                reporter=usage_reporter or _ignore,
            ),
            SessionTrackerHook(tracker),
            ToolLoggingHook(ToolCallTracker()),
        ],
    )


def build_judge_prompt(
    *,
    spec_body: str,
    ticket_id: str,
    ticket_title: str,
    ticket_scope: str,
    ticket_done_when: str,
    diff: str,
    ci_log: str,
    agent_report: str,
) -> str:
    done_section = f"\nDone when: {ticket_done_when}\n" if ticket_done_when else ""
    return f"""Spec:
{spec_body}

Ticket {ticket_id}: {ticket_title}
Scope: {ticket_scope}
{done_section}
CI results:
{ci_log}

Coding agent report:
{agent_report}

Diff (ticket branch vs spec branch):
{diff}
"""
