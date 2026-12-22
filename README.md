# feature-coder

Agentic "spec in, PR out" chain on Mistral Workflows. A PO-authored spec lives in
the target repo under `specs/<id>/spec.md`; the chain reads approved tickets
from `specs/<id>/tickets.md` on `spec/<id>`, builds each ticket test-first in a
throwaway MistralSandbox, slice-checks it, and opens one PR per spec.

Milestone 1 target: `Avelarian/fambank` (Rust hexagonal + Angular + Postgres).

## Run

```bash
uv sync --extra dev
uv run python -m unittest discover -t . -s tests   # all tests via unittest
uv run python -m pytest tests -q               # + workflow tests (time-skipping)
uv run ruff check . && uv run ruff format --check .
uv run mypy --strict src tests                 # types
```

Worker / Studio deployment: `uv run python -m feature_coder.worker`, or deploy the
managed workflow in Mistral Studio and trigger:

```bash
POST /v1/workflows/feature_coder/execute {"spec_id": "001", "cap_eur": 2.0, "max_tickets": 1}
```

`max_tickets` is optional and must be positive. It counts tickets integrated
during the current run, not tickets already present on the spec branch. After
that many integrations, the result status is `paused_max_tickets` and the spec
PR is still created or updated. Omit it for no limit.

Signals: `tickets_approved` (after tickets.md is approved on the spec branch),
`answers` (payload: string) for spec ambiguities on `specs/<id>/questions.md`, and `resume`
after `infra_unavailable`. Agent sandbox/tool failures use infrastructure backoff, never
`questions.md` or `answers`. The `get_status` query returns the current status.

## Usage cost and spec PR

A `PostLlmCall` hook meters input, cached input, and output tokens using an
explicit per-model EUR price table. Unknown models and missing or zero usage
after LLM calls fail loudly. Usage snapshots travel in heartbeat details so a
timeout or retry still counts its cost against `cap_eur`.

The spec PR lists every integrated ticket and a cumulative recorded-cost ledger
keyed by workflow execution ID. Re-processing an execution replaces its ledger
entry. Existing PRs are updated on every run; new PRs are created only for
`completed` and `paused_max_tickets`. Usage before this meter was introduced is
labelled unmetered.

## GitHub access and failures

Worker Git operations use REST only with `GITHUB_TOKEN`; a missing token fails
before any model call with `GITHUB_TOKEN missing`. REST 4xx responses are hard
errors with status and body excerpt. REST 5xx responses and timeouts are
infrastructure errors and use backoff without consuming a coding attempt.
Branch, file-write, and fast-forward results are read back and verified.

The coding sandbox clones a public URL without push credentials. It has no
`GitHubBinding` or GitHub PAT. The agent returns full UTF-8 file contents and
null-content deletions, never a commit or push. The worker validates the complete
change set and writes one atomic commit through the Git Data API.

CI, protected-path checks, fast-forward, and ticket results use the actual head
SHA returned by the worker. Fast-forward also verifies that the ticket branch
still points to that SHA before updating the spec branch with `force: false`.

## Sandbox images

Tickets requiring `frontend` use the frontend image; all others use the backend
image. The defaults are code constants:

- Backend: `docker.io/library/rust:1-bookworm`, with
  `rustup component add rustfmt clippy` in the sandbox setup script.
- Frontend: `docker.io/library/node:22-bookworm`.

Both setups first ensure Python 3.12 or newer for the SDK file-system helper.
The Bookworm images ship Python 3.11, so older runtimes conditionally install
pinned `uv 0.13.13` and Python `3.12.16` from GitHub using an explicit Python
mirror and link `/usr/local/bin/python3` to the new runtime. Images that already provide
Python 3.12+ skip the download. The setup timeout is 600 seconds.

Override them with the plain environment variables
`CODER_BACKEND_SANDBOX_IMAGE` and `CODER_FRONTEND_SANDBOX_IMAGE`. Unset or empty
values use the defaults. No Secrets Manager entries or registry setup are
required. Mixed backend/frontend tickets use the frontend image locally and CI
judges backend.

The Dockerfiles under `sandbox/` are retained for later but are not wired into
the runtime. Pre-built custom images are a deferred optimisation; the current
choice uses official tagged images and avoids new infrastructure.

The sandbox uses `Network.all()` for the first controlled run. It has no Postgres;
the agent runs database-free checks and CI judges the full required suite.

## Ticket format, checks, and infrastructure

The workflow reads `specs/<id>/tickets.md` from `spec/<id>` and does not
regenerate or overwrite it. Tickets support path/glob `scope`, `blocked_by`,
optional `checks`, and an optional testable `done_when` sentence. Scope and
`done_when` are included in the coder prompt.

- `checks` defaults to `[backend]` for every ticket when omitted. Declare
  `[backend, frontend]` explicitly when frontend is required. Only required
  checks decide the verdict; other red checks are reported as ignored.
- Sandbox, GitHub 5xx, and CI timeouts use durable exponential backoff (5s base,
  doubling to a 60s cap) without consuming code attempts. The optional
  `infra_backoff_base_seconds` workflow input overrides the base. Retry logs
  include activity, error type, consecutive retry count, and delay.
- Pending or missing CI checks wait on a 60-second workflow timer and consume no
  infra retries. `ci_timeout_seconds` configures the CI timeout, default 1800.
- Five consecutive infra failures pause with `infra_unavailable` until `resume`.
  The 60-minute ticket deadline stops only new branches, attempts, and sessions;
  a returned result is always written and checked. Long activities heartbeat
  immediately and every 30s with a 90s heartbeat timeout.
- Agent sessions are cancelled on every exit and log their ID and final status.
  Each completed tool call logs only its name, duration, and ok/error outcome.

## Layout

See `AGENTS.md`. Decisions in `docs/adr/`; plans in `docs/plan-milestone-1.md`
and `docs/plan-stability.md`.
