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
Fast-forward uses `force: false`, verifies that the source still matches the
worker-written SHA, and fails unless the target ref subsequently matches that
SHA. `open_pr` creates or updates the PR for the head branch and returns only a
validated HTTPS GitHub PR URL. `write_text` is a no-op when content is unchanged.

The coding sandbox runs Git only for a public clone and local inspection. It has
no `GitHubBinding`, GitHub PAT, or push credentials in its environment, prompts,
or setup scripts. Worker Git operations have no sandbox fallback.

Branches are `ticket/<spec>-<id>-a<n>` and `spec/<id>`; never the default
branch. Updating an existing PR by head branch keeps retries and restarts
from opening duplicates. While a spec is unmerged, integration checks ignore
attempt branches identical to `main`, so a failed setup-only attempt does not
mark its ticket complete.

## Atomic file-change amendment

The ADR 0005 writer is wired into the agent/workflow path: validated structured
changes, blobs, one tree, at most one visible commit per attempt, a non-forced
ref update, and read-back of the actual head SHA. Same-tree retries are no-ops,
and reusing an attempt key with a different tree is a hard failure.

Agent calls and worker writes use separate idempotency keys per spec, ticket,
and attempt. Completed agent infrastructure failures advance an idempotency
generation (`/i<n>`) because repeated keys replay the first result; `Running` and
`Busy` retries keep the same key. The ticket branch and attempt number do not
change. CI, protected-path checks, fast-forward, and ticket results all use the
SHA returned by the worker, never one supplied by the agent.
