# ADR 0003: GitHub access and idempotent git operations

Status: accepted.

Worker GitHub reads and writes use a fine-grained PAT in `GITHUB_TOKEN` over
REST only. `GH_TOKEN` is not a fallback; a missing `GITHUB_TOKEN` fails before
any model call with `GITHUB_TOKEN missing`. REST 4xx responses raise structured
hard errors with status and a bounded body excerpt. REST 5xx responses and
timeouts raise infrastructure errors, so workflow backoff retries them without
consuming a coding attempt.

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
