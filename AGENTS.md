# feature-coder

Agentic "spec in, PR out" chain. Orchestration: Mistral Workflows (Python SDK
`mistralai-workflows`, Temporal-based durable execution). The coder is a
`mistralai-agents` agent running in a MistralSandbox. Target projects are plain
GitHub repos; the chain pushes `ticket/*` and `spec/*` branches and opens PRs.

## Layout

- `src/feature_coder/models.py` — plain dataclasses for specs, tickets, results.
- `src/feature_coder/parsing.py` — front matter / tickets.md parsing (pure).
- `src/feature_coder/decisions.py` — pure decision logic (attempts, cap, cycles).
- `src/feature_coder/gitio.py` — all I/O (GitHub, sandbox, slice checks).
- `src/feature_coder/agent.py` — coder agent definition.
- `src/feature_coder/activities/` — Temporal activities wrapping gitio.
- `src/feature_coder/workflows/feature_coder.py` — the workflow.
- `src/feature_coder/worker.py` — worker entrypoint.

## Rules

- Workflow code is deterministic: every side effect goes through an activity.
- Every activity is idempotent: a retry must never push twice or open two PRs.
- Never push to a target repo's default branch.
- Secrets only via env / Studio Secrets Manager / connector credentials.
- Stack: Python 3.12, uv, ruff, mypy --strict, pytest. Decisions in docs/adr/.

## Protected paths in target repos (never changed by the coder agent)

`AGENTS.md`, `GLOSSARY.md`, `docs/adr/`, `.agents/`, CI files.
