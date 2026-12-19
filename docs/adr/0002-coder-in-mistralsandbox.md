# ADR 0002: coder agent runs in a throwaway MistralSandbox

Status: accepted.

Each ticket attempt runs a `mistralai-agents` agent (`mistral-large-4-0`,
max 60 iterations) in a fresh `MistralSandbox` seeded by `setup_script` with a
clone of the target repo on the ticket branch. The agent commits on the ticket
branch and answers with structured output (commit SHA, report, questions.md).
Slice checks come from GitHub Actions check-run polling on the pushed commit.
Only required checks decide the verdict; pending or missing required checks use
infra backoff, with a 30-minute CI timeout.
