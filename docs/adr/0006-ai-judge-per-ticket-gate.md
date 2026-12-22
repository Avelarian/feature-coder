# ADR 0006: AI judge as per-ticket coherence gate

Status: proposed; part of milestone 3 plan.

The coding agent's output is gated by two independent checks before a ticket
is integrated into the spec branch. CI slice checks verify technical
correctness (tests pass, linters clean, formatting correct). The AI judge
verifies semantic coherence: does the diff actually solve the ticket, respect
its scope, and align with the spec's direction?

The judge is a single LLM call with structured output, not an agent loop and
not a durable agent. It runs as a workflow activity after CI passes and
before fast-forward. Its context is limited to: the ticket, the spec body,
the diff (ticket branch vs spec branch head), CI results, and the coding
agent's report.

When the judge finds the changes incoherent, its feedback becomes the
`fix_report` for the next attempt — the same mechanism used for CI failures.
The judge consumes an attempt from the same 3-attempt budget. CI failure
takes precedence: if CI is red, the judge does not run (technical fixes are
cheaper and more deterministic).

The judge model uses the same per-model EUR pricing and `UsageReporter`
metering as the coding agent. Its cost counts toward the run cap.

Rationale: CI cannot detect semantically wrong code that compiles and passes
tests — code that solves the wrong problem, implements a different approach
than the spec describes, or misses acceptance criteria. The judge catches
these before they reach the spec branch, reducing the need for human review
of individual tickets.

Calibration: the judge's coherence calls are compared against human
assessment on already-merged PRs (starting with fambank PR #9) before its
feedback is trusted to drive fix-mode iterations autonomously.
