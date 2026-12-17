# ADR 0003: GitHub access and idempotent git operations

Status: accepted.

GitHub reads/writes use PyGithub with a fine-grained PAT (env `GITHUB_TOKEN`,
scope: fambank contents + pull requests only); in Studio the same operations
use the `github_app` connector credential. Branches: `ticket/<spec>-<id>-a<n>`
and `spec/<id>`; never the default branch. `open_pr` looks up an existing open PR
by head branch before creating, so a retry or restart never opens two PRs.
`write_text` is a no-op when content is unchanged.
