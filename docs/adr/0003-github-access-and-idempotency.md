# ADR 0003: GitHub access and idempotent git operations

Status: accepted; amended by ADR 0005.

Worker GitHub reads and writes use a fine-grained PAT in `GITHUB_TOKEN` over
REST only. `GH_TOKEN` is not a fallback; a missing `GITHUB_TOKEN` fails before
any model call with `GITHUB_TOKEN missing`. A preflight before other run I/O
maps a 401 to the clear hard error `GITHUB_TOKEN expired, revoked, or invalid`.
REST 4xx responses raise structured hard errors with status and a bounded body
excerpt. REST 5xx responses and timeouts raise infrastructure errors, so
workflow backoff retries them without consuming a coding attempt.

Branch creation and file writes are verified by reading the resulting ref.
Fast-forward uses `force: false` and fails unless the target ref subsequently
matches the expected source SHA. `open_pr` creates or updates the PR for the
head branch and returns only a validated HTTPS GitHub PR URL. `write_text` is a
no-op when content is unchanged.

The coding sandbox is the only component that runs Git commands. It clones a
public URL and uses `GitHubBinding` for clone/push credentials; no PAT is
embedded in its setup script or prompt. Worker Git operations have no sandbox
fallback. Sandbox Proxy and binding failures remain visible infrastructure
errors.

Branches are `ticket/<spec>-<id>-a<n>` and `spec/<id>`; never the default
branch. Updating an existing PR by head branch keeps retries and restarts
from opening duplicates.

## Atomic file-change amendment

PR 1 adds the ADR 0005 writer: validated structured changes, blobs, one tree,
at most one visible commit per attempt, a non-forced ref update, and read-back
of the actual head SHA. Same-tree retries are no-ops. This writer is not yet
wired into the agent/workflow path.

The `GitHubBinding` paragraph above describes the pre-PR 2 implementation. The
ADR 0005 target removes that binding and all sandbox push credentials; PR 2
will perform that wiring and removal.
