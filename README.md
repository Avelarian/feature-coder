# feature-coder

Agentic "spec in, PR out" chain on Mistral Workflows. A PO-authored spec lives in
the target repo under `specs/<id>/spec.md`; the chain drafts tracer-bullet
tickets, waits for approval, builds each ticket test-first in a throwaway
MistralSandbox, slice-checks it, and opens one PR per spec.

Milestone 1 target: `Avelarian/fambank` (Rust hexagonal + Angular + Postgres).

## Run

```bash
uv sync --extra dev
uv run python -m unittest discover -t . -s tests   # all tests via unittest
uv run python -m pytest tests -q               # + workflow tests (time-skipping)
uv run ruff check . && uv run mypy src tests   # lint + types
```

Worker / Studio deployment: `uv run python -m feature_coder.worker`, or deploy the
managed workflow in Mistral Studio and trigger:

```bash
POST /v1/workflows/feature_coder/execute {"spec_id": "001", "cap_eur": 2.0}
```

Signals: `tickets_approved` (after tickets.md is drafted) and `answers`
(payload: string) when the run pauses on `specs/<id>/questions.md`.

## Layout

See `AGENTS.md`. Decisions in `docs/adr/`, plan in `docs/plan-milestone-1.md`.
