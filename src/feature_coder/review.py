"""AI review: judge agent for per-ticket coherence checks, spec-level review.

All reviewers are single LLM calls with structured output — no sandbox, no
tools, no agent loop.
"""

from __future__ import annotations

import os
from collections.abc import Callable

from mistralai import agents
from pydantic import BaseModel

from .agent_hooks import (
    SessionTracker,
    SessionTrackerHook,
    ToolCallTracker,
    ToolLoggingHook,
    UsageMeterHook,
    make_structured_output_hook,
)
from .costing import UsageSnapshot, price_for_model

JUDGE_MODEL = os.environ.get("JUDGE_MODEL", os.environ.get("CODER_MODEL", "mistral-large-4-0"))
REVIEW_MODEL = os.environ.get("REVIEW_MODEL", os.environ.get("CODER_MODEL", "mistral-large-4-0"))
APPROVER_MODEL = os.environ.get(
    "APPROVER_MODEL", os.environ.get("CODER_MODEL", "mistral-large-4-0")
)

APPROVER_INSTRUCTIONS = """You are the merge approver of the feature-coder chain.
You make the final decision on whether a spec PR should be merged.

You are INDEPENDENT from the reviewer. You receive the reviewer's findings
but make your own judgment. Do not rubber-stamp the reviewer's conclusion.

You look at the full picture:
- The diff itself (does it look correct and complete?)
- The spec and tickets (does it solve the right problem?)
- The reviewer's findings (are they valid? did the reviewer miss anything?)
- CI results (are all checks green?)
- The danger rating (is it justified?)

You approve only when you are confident the code is correct, complete, and
safe to merge. When in doubt, do not approve — a human will decide.

Return your decision as structured output.
"""

TICKET_REVIEWER_INSTRUCTIONS = """You are the ticket reviewer of the feature-coder chain.
You review a spec's ticket breakdown before coding starts and decide whether
the tickets are ready to implement.

You check:
- Each ticket has a clear, testable done_when condition
- Ticket scopes are specific enough to guide implementation
- Dependencies (blocked_by) form a valid DAG with no cycles
- The breakdown covers the spec's functional requirements
- No ticket is too large (should be implementable in one session)
- No ticket overlaps another's scope

Be rigorous but fair. Minor wording issues are not rejection-worthy.
Missing done_when, vague scopes, circular dependencies, or missing
functional requirements ARE rejection-worthy.

Return your verdict as structured output.
"""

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
    output_model: type[BaseModel] | None = None,
) -> agents.Agent:
    price_for_model(model)
    tracker = session_tracker or SessionTracker()

    def _ignore(snapshot: UsageSnapshot) -> None:
        del snapshot

    hooks: list[agents.Hook] = [
        UsageMeterHook(
            model=model,
            reporter=usage_reporter or _ignore,
        ),
        SessionTrackerHook(tracker),
        ToolLoggingHook(ToolCallTracker()),
    ]
    if output_model is not None:
        hooks.append(make_structured_output_hook(output_model))
    return agents.Agent(
        model=model,
        name=name,
        instructions=instructions,
        max_iterations=5,
        hooks=hooks,
    )


def build_judge_agent(
    *,
    usage_reporter: Callable[[UsageSnapshot], None] | None = None,
    session_tracker: SessionTracker | None = None,
    output_model: type[BaseModel] | None = None,
) -> agents.Agent:
    return _build_review_agent(
        name="feature-coder-judge",
        instructions=JUDGE_INSTRUCTIONS,
        model=JUDGE_MODEL,
        usage_reporter=usage_reporter,
        session_tracker=session_tracker,
        output_model=output_model,
    )


def build_standards_reviewer(
    *,
    usage_reporter: Callable[[UsageSnapshot], None] | None = None,
    session_tracker: SessionTracker | None = None,
    output_model: type[BaseModel] | None = None,
) -> agents.Agent:
    return _build_review_agent(
        name="feature-coder-standards-reviewer",
        instructions=STANDARDS_INSTRUCTIONS,
        model=REVIEW_MODEL,
        usage_reporter=usage_reporter,
        session_tracker=session_tracker,
        output_model=output_model,
    )


def build_spec_reviewer(
    *,
    usage_reporter: Callable[[UsageSnapshot], None] | None = None,
    session_tracker: SessionTracker | None = None,
    output_model: type[BaseModel] | None = None,
) -> agents.Agent:
    return _build_review_agent(
        name="feature-coder-spec-reviewer",
        instructions=SPEC_INSTRUCTIONS,
        model=REVIEW_MODEL,
        usage_reporter=usage_reporter,
        session_tracker=session_tracker,
        output_model=output_model,
    )


def build_approver_agent(
    *,
    usage_reporter: Callable[[UsageSnapshot], None] | None = None,
    session_tracker: SessionTracker | None = None,
    output_model: type[BaseModel] | None = None,
) -> agents.Agent:
    return _build_review_agent(
        name="feature-coder-approver",
        instructions=APPROVER_INSTRUCTIONS,
        model=APPROVER_MODEL,
        usage_reporter=usage_reporter,
        session_tracker=session_tracker,
        output_model=output_model,
    )


def build_ticket_reviewer(
    *,
    usage_reporter: Callable[[UsageSnapshot], None] | None = None,
    session_tracker: SessionTracker | None = None,
    output_model: type[BaseModel] | None = None,
) -> agents.Agent:
    return _build_review_agent(
        name="feature-coder-ticket-reviewer",
        instructions=TICKET_REVIEWER_INSTRUCTIONS,
        model=REVIEW_MODEL,
        usage_reporter=usage_reporter,
        session_tracker=session_tracker,
        output_model=output_model,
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


def build_approver_prompt(
    *,
    spec_body: str,
    tickets_md: str,
    diff: str,
    standards_summary: str,
    standards_findings: str,
    spec_summary: str,
    spec_findings: str,
    danger_level: str,
    danger_reasons: str,
    ci_state: str,
    auto_merge: bool,
) -> str:
    merge_section = (
        "\nYou are authorized to approve and merge this PR if you judge it safe."
        if auto_merge
        else "\nYou are NOT authorized to merge. Only approve or recommend."
    )
    return f"""Spec:
{spec_body}

Tickets:
{tickets_md}

Diff (spec branch vs main):
{diff}

Reviewer — Standards axis:
{standards_summary}
{standards_findings}

Reviewer — Spec axis:
{spec_summary}
{spec_findings}

Danger rating: {danger_level} — {danger_reasons}
CI state: {ci_state}
{merge_section}
"""


def build_ticket_review_prompt(
    *,
    spec_body: str,
    tickets_md: str,
) -> str:
    return f"""Spec:
{spec_body}

Ticket breakdown:
{tickets_md}

Review the tickets above. Are they ready to implement?
Return your verdict as structured output with:
- approved: true if all tickets are clear and implementable, false otherwise
- feedback: specific issues if rejected, or confirmation if approved
"""
