# ADR 0002: coder agent runs in a throwaway MistralSandbox

Status: accepted; file delivery amended by ADR 0005.

Each ticket attempt runs a `mistralai-agents` agent (`mistral-large-4-0`,
max 60 iterations) in a fresh `MistralSandbox` seeded by `setup_script` with a
public clone of the target repo on the ticket branch. The clone has no push
credentials. The agent returns structured file changes, a report, and optional
questions; it never commits or pushes. The worker validates and commits the
changes, then returns the actual head SHA.

Slice checks come from GitHub Actions check-run polling on that worker-written
SHA. Protected-path checks and fast-forward also use the same SHA. Only required
checks decide the verdict. Pending or missing required checks wait on a workflow
timer without consuming infra retries. CI has a configurable timeout, default 30
minutes; CI timeout and GitHub 5xx/timeouts use infra backoff.

## Per-project images

Tickets requiring `frontend` use the frontend image; all others use the backend
image. The default references are code constants:
`docker.io/library/rust:1-bookworm` and `docker.io/library/node:22-bookworm`.
Plain environment variables `CODER_BACKEND_SANDBOX_IMAGE` and
`CODER_FRONTEND_SANDBOX_IMAGE` override them; unset or empty values use the
defaults. No Secrets Manager entries or registry setup are required.

Backend setup runs `rustup component add rustfmt clippy` at sandbox start.
Both project setups also ensure Python 3.12 or newer because the installed SDK
file-system helper uses Python 3.12 syntax. Bookworm provides Python 3.11, so
the shared setup conditionally installs pinned `uv 0.13.13` and Python
`3.12.16` from GitHub using an explicit Python mirror and links
`/usr/local/bin/python3` to that runtime.
Images already providing Python 3.12+ skip the download. The setup timeout is
600 seconds. Mixed backend/frontend tickets use the frontend image locally and
CI judges backend. Tags are used instead of digests to keep the configuration
simple.

The Dockerfiles under `sandbox/` are retained but not wired into the runtime.
Pre-built custom images are a deferred optimisation to reduce startup work;
the current choice uses official images and needs no new infrastructure.

The sandbox uses `Network.all()` for the first controlled run. The prompt states
that no Postgres is available: the agent runs database-free checks and CI judges
the full required suite. Egress hardening is deferred until after that run.

## Idempotency and cleanup

`Agent.run` uses an idempotency key per spec, ticket, and attempt. The worker
uses a separate key for the atomic write. Every exit path cancels the session,
including infrastructure exceptions and `Busy`/`Running` outcomes, and logs its
ID and actual final status. Retries preserve the existing idempotency-generation
rules. Long activities emit immediate and background heartbeats with live details;
the coder's usage hook publishes cost snapshots as defined in ADR 0004.
