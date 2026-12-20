# ADR 0002: coder agent runs in a throwaway MistralSandbox

Status: accepted; file delivery amended by ADR 0005.

Each ticket attempt runs a `mistralai-agents` agent (`mistral-large-4-0`,
max 60 iterations) in a fresh `MistralSandbox` seeded by `setup_script` with a
clone of the target repo on the ticket branch. The agent commits on the ticket
branch and answers with structured output (commit SHA, report, questions.md).
Slice checks come from GitHub Actions check-run polling on the pushed commit.
Only required checks decide the verdict; pending or missing required checks use
infra backoff, with a 30-minute CI timeout.

## Pre-PR 2 behavior and target

The commit/push flow above describes the existing pre-PR 2 implementation. PR 1
adds the worker-side file-change primitives from ADR 0005 without wiring them
into this flow.

The target design is a public, read-only clone from which the agent returns
structured file changes and never pushes. The sandbox has no `GitHubBinding` or
GitHub PAT; the worker validates and commits the changes and returns the actual
head SHA. PR 2 will remove the old push instructions and binding.
