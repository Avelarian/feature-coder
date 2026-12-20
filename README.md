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
`answers` (payload: string) when the run pauses on `specs/<id>/questions.md`, and `resume`
after `infra_unavailable`. The `get_status` query returns the current status.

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

Tickets requiring `frontend` use `CODER_FRONTEND_SANDBOX_IMAGE`; all others use
`CODER_BACKEND_SANDBOX_IMAGE`. A missing selected setting fails before any model
call. Mixed backend/frontend tickets use the frontend image locally and CI judges
backend.

The Dockerfiles are `sandbox/backend/Dockerfile` and
`sandbox/frontend/Dockerfile`. Both images must be public and provide shell,
`python3`, git, and a non-root `appuser` with a writable `/workspace`. Backend
adds Rust/Cargo, Rustfmt, and Clippy; frontend adds Node 22 and npm.

Before deployment, build and publish both images and store their references in
Studio Secrets Manager as `coder_backend_sandbox_image` and
`coder_frontend_sandbox_image`, bound to the corresponding environment variables.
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
- Sandbox, GitHub 5xx, and CI infrastructure failures use durable exponential
  backoff (5s base, doubling to a 60s cap) without consuming code attempts. The
  optional `infra_backoff_base_seconds` workflow input overrides the base.
  Retry logs include activity, error type, consecutive retry count, and delay.
- Five consecutive infra failures pause with `infra_unavailable` until `resume`.
  Tickets have a 60-minute deadline; long activities heartbeat every 30s with a
  90s heartbeat timeout.

## Layout

See `AGENTS.md`. Decisions in `docs/adr/`, plan in `docs/plan-milestone-1.md`.
