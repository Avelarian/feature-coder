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

The spec PR body lists every integrated ticket and keeps one recorded-cost ledger
entry per stable workflow execution ID. Merging the same execution replaces its
entry rather than adding it again, making body updates idempotent across activity
retries and workflow replay. Existing PRs are updated on every run; new PRs are
created only for `completed` and `paused_max_tickets`. Costs recorded before the
stability meter are explicitly labelled unmetered.

The coding sandbox runs Git only for a public clone and local inspection. It has
no `GitHubBinding`, GitHub PAT, or push credentials in its environment, prompts,
or setup scripts. Worker Git operations have no sandbox fallback.

Branches are `ticket/<spec>-<id>-a<n>` and `spec/<id>`; never the default
branch. Updating an existing PR by head branch keeps retries and restarts
from opening duplicates. While a spec is unmerged, integration checks ignore
attempt branches identical to `main`, so a failed setup-only attempt does not
mark its ticket complete.

Every attempt starts from the current `spec/<id>` head. An empty attempt branch
behind that head is fast-forwarded with `force: false`; a branch whose base is
current is reused. A diverged branch is preserved and a new, highest-numbered
attempt branch is created from the spec head instead. Attempts above the
three-attempt cap are proposed but not created, and the workflow blocks before
calling the agent.

A GitHub 422 saying the integration update is not a fast forward produces
`integration_diverged`, not an execution failure. The result reports the target
and source SHAs, preserves the green branch and its cost, excludes the current
attempt from the attempt count, and opens no spec PR. Automated merging remains
out of scope; other 422 errors remain hard failures.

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
