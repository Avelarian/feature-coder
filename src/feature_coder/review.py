"""AI review: judge agent for per-ticket coherence checks, spec-level review.

All reviewers are single LLM calls with structured output — no sandbox, no
tools, no agent loop.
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
REVIEW_MODEL = os.environ.get("REVIEW_MODEL", os.environ.get("CODER_MODEL", "mistral-large-4-0"))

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

STANDARDS_INSTRUCTIONS = """You are the standards reviewer of the feature-coder chain.
You review a spec branch diff for code quality against the project's AGENTS.md
standards. You do NOT run code and do NOT check if tests pass (CI did that).

You look for:
- Code style violations and inconsistent patterns
- Missing or inadequate test coverage for new code
- Error handling gaps (silent failures, missing error cases)
- Security issues (secrets, injection, auth bypass, unsafe deserialization)
- Architecture violations (layering, dependency direction, module boundaries)

Be rigorous but fair. Style nits are "info". Missing error handling or test
coverage are "warning". Security issues and architecture violations are "error".

Return your findings as structured output.
"""

SPEC_INSTRUCTIONS = """You are the spec compliance reviewer of the feature-coder chain.
You review a spec branch diff against the spec and tickets. You do NOT run code
and do NOT review code style (that is a separate review).

You look for:
- Acceptance criteria from the spec that are not met
- Ticket scope violations (changes outside the declared scope)
- done_when conditions that are not satisfied
- Missing functionality described in the spec
- Scope creep (features not requested in the spec)

Be rigorous but fair. Minor deviations are "info". Missing acceptance criteria
are "warning". Major spec violations or missing core functionality are "error".

Return your findings as structured output.
"""


def _build_review_agent(
    *,
    name: str,
    instructions: str,
    model: str,
    usage_reporter: Callable[[UsageSnapshot], None] | None = None,
    session_tracker: SessionTracker | None = None,
) -> agents.Agent:
    price_for_model(model)
    tracker = session_tracker or SessionTracker()

    def _ignore(snapshot: UsageSnapshot) -> None:
        del snapshot

    return agents.Agent(
        model=model,
        name=name,
        instructions=instructions,
        max_iterations=1,
        hooks=[
            UsageMeterHook(
                model=model,
                reporter=usage_reporter or _ignore,
            ),
            SessionTrackerHook(tracker),
            ToolLoggingHook(ToolCallTracker()),
        ],
    )


def build_judge_agent(
    *,
    usage_reporter: Callable[[UsageSnapshot], None] | None = None,
    session_tracker: SessionTracker | None = None,
) -> agents.Agent:
    return _build_review_agent(
        name="feature-coder-judge",
        instructions=JUDGE_INSTRUCTIONS,
        model=JUDGE_MODEL,
        usage_reporter=usage_reporter,
        session_tracker=session_tracker,
    )


def build_standards_reviewer(
    *,
    usage_reporter: Callable[[UsageSnapshot], None] | None = None,
    session_tracker: SessionTracker | None = None,
) -> agents.Agent:
    return _build_review_agent(
        name="feature-coder-standards-reviewer",
        instructions=STANDARDS_INSTRUCTIONS,
        model=REVIEW_MODEL,
        usage_reporter=usage_reporter,
        session_tracker=session_tracker,
    )


def build_spec_reviewer(
    *,
    usage_reporter: Callable[[UsageSnapshot], None] | None = None,
    session_tracker: SessionTracker | None = None,
) -> agents.Agent:
    return _build_review_agent(
        name="feature-coder-spec-reviewer",
        instructions=SPEC_INSTRUCTIONS,
        model=REVIEW_MODEL,
        usage_reporter=usage_reporter,
        session_tracker=session_tracker,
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


def build_review_prompt(
    *,
    spec_body: str,
    tickets_md: str,
    agents_md: str,
    diff: str,
    verify_log: str,
) -> str:
    return f"""Spec:
{spec_body}

Tickets:
{tickets_md}

AGENTS.md (standards reference):
{agents_md}

Verify results:
{verify_log}

Diff (spec branch vs main):
{diff}
"""
