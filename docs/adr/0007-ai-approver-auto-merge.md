# ADR 0007: AI approver for spec PR merge

Status: proposed; part of milestone 3 plan. Supersedes the "I merge every PR"
policy when `auto_merge=true`.

The spec PR is reviewed by two independent AI systems before merge. The
spec-level reviewer (two LLM calls: Standards axis and Spec axis) produces
findings and a danger rating (low/medium/high), posted as a PR comment. The
AI approver is a separate, independent session that reads the PR diff, spec,
tickets, reviewer findings, and CI results, then makes its own judgment. It
does not rubber-stamp the reviewer's conclusion.

When `auto_merge=true` (workflow input, default `false`), the danger rating
is low, and all required CI checks are green, the approver approves and merges
the spec PR. In all other cases it leaves explanatory comments and the
workflow pauses with status `awaiting_human_merge`.

The GitHub token requires merge permission (contents:write on the default
branch) in addition to the existing contents and pull-requests permissions.
This must be verified before enabling `auto_merge=true`.

## Calibration requirement

Auto-merge is disabled by default. It is enabled per-run via the
`auto_merge` workflow input only after a calibration bar is met: 3
consecutive spec PRs where the approver's merge recommendation matched the
human's merge decision, the per-ticket judge's coherence calls matched human
assessment, and no false-positive errors were raised on clean PRs.

A read-only calibration mode (`calibration_pr` workflow input) runs all
review, judge, and approver activities against an existing PR number without
posting comments or merging, returning results as workflow output for
comparison with human review.

## Safety properties

- The approver only merges when danger=low. Medium and high always defer to
  a human.
- The approver is independent from the reviewer — a shared blind spot in one
  prompt does not propagate to the other.
- `auto_merge` defaults to `false`. Every run that merges does so by explicit
  opt-in.
- All approver actions (approve, merge, comment) are logged with the same
  content-free logging pattern as tool calls.
- The merge is a standard GitHub merge (merge commit), not a force-push or
  direct push to the default branch.
