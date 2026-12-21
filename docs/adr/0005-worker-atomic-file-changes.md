# ADR 0005: worker-validated atomic file changes

Status: accepted; implemented in PR 1 and wired into the coding flow in PR 2.

The coding agent returns structured file changes and a report, not a commit SHA.
It works on a public clone without push credentials in a fresh, throwaway
`MistralSandbox` and never pushes. The sandbox has no `GitHubBinding` and no
GitHub PAT in its environment, prompts, or setup scripts.

The worker validates the complete change set before any write. Paths must be
normalized repository-relative UTF-8 paths within the ticket's scope globs.
Protected paths, traversal, absolute paths, duplicate entries, binary content,
and non-UTF-8 content are hard failures. A null content value deletes a file;
other values create or modify UTF-8 text files.

Writes use the Git Data API rather than one Contents API call per file. The
worker reads the current head and tree, creates blobs, creates one tree based on
that head, and creates at most one commit containing the ticket/attempt
idempotency key. It then updates the branch ref with `force: false` and reads
back the ref and commit. The returned head SHA is the SHA GitHub actually
reports, never one supplied by the agent.

If the current head already has the resulting tree, the write is a no-op and
returns that head. This makes retries idempotent per ticket and attempt.
Reusing an attempt's idempotency key with a different resulting tree is a hard
failure. A concurrent head update or other refused fast-forward is also a hard
error and is never forced.

Atomicity applies to the visible branch ref. A failure after creating Git
objects but before updating the ref can leave unreachable blobs, trees, or
commits, but cannot expose a partial file change on the branch.

The workflow uses the worker-returned SHA for CI, protected-path checks,
fast-forward, and ticket results. Fast-forward also verifies that the ticket
branch still points to that SHA before updating the spec branch.
