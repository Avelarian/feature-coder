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
checks decide the verdict; pending or missing required checks use infra backoff,
with a 30-minute CI timeout.

## Per-project images

Tickets requiring `frontend` use `CODER_FRONTEND_SANDBOX_IMAGE`; all other
tickets use `CODER_BACKEND_SANDBOX_IMAGE`. A missing selected setting fails
before any model call. Thus backend tickets use the Rust image, while mixed
backend/frontend tickets use the frontend image locally and CI judges backend.

Both images are public, run as non-root `appuser`, and provide shell, `python3`,
and git. The backend image adds Rust/Cargo, Rustfmt, and Clippy; the frontend
image adds Node 22 and npm. Their Dockerfiles live under `sandbox/`.

The sandbox uses `Network.all()` for the first controlled run. The prompt states
that no Postgres is available: the agent runs database-free checks and CI judges
the full required suite. Egress hardening is deferred until after that run.

## Idempotency and cleanup

`Agent.run` uses an idempotency key per spec, ticket, and attempt. The worker
uses a separate key for the atomic write. Completed turns cancel the session in
`finally`; `Busy` and `Running` turns stay active for an idempotent retry and
raise infrastructure errors. Token-usage cost accounting and the hard cost cap
are unchanged.
