# ADR 0003: GitHub access and idempotent git operations

Status: accepted.

GitHub reads/writes use a fine-grained PAT (env `GITHUB_TOKEN`, scope: fambank
contents + pull requests only) over REST, including in Studio. The `github_app`
connector returned 401 for the deployment identity, so it is not used for Git
I/O. Branches: `ticket/<spec>-<id>-a<n>`
and `spec/<id>`; never the default branch. `open_pr` looks up an existing open PR
by head branch before creating, so a retry or restart never opens two PRs.
`write_text` is a no-op when content is unchanged.
