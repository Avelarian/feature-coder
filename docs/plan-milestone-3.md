# Plan: milestone 3 — AI judge, verify phase, AI approver

Goal: close the loop from "AI advises" to "AI decides." A per-ticket AI judge
gates whether each ticket's changes are coherent with the ticket and spec
direction. A spec-level AI review produces findings and a danger rating. A
separate AI approver session merges the spec PR when the danger is low.

Decisions recorded in ADR 0006 (AI judge) and ADR 0007 (AI approver).

## Workflow changes

```
1. Load spec from main, create spec/<id> branch
2. Read tickets from spec branch
3. AI ticket review (auto_approve_tickets=true, default)
   ├─ Approved → proceed to ticket loop
   ├─ Rejected → status=tickets_rejected, write ticket_review.md, end
   └─ auto_approve_tickets=false → wait for human tickets_approved signal

For each ticket (up to 3 attempts):
  1. Coding agent runs in sandbox → produces changes
  2. Worker writes changes to ticket branch
  3. CI slice checks (technical: tests, lint, fmt)
  4. AI judge reviews coherence (semantic: does it solve the ticket?)
     ├─ Coherent → fast-forward to spec branch, ticket done
     ├─ Not coherent → fix mode (judge feedback as fix_report)
     ├─ Questions raised → status=questions_raised, write questions.md, END
     └─ 3 attempts exhausted → blocked
  5. Protected path check

After all tickets:
  6. Verify phase: static checks + full CI on spec branch head
  7. Spec-level AI review: two separate LLM calls (Standards + Spec axes)
     → findings + danger rating posted as PR comment
  8. Open/update spec PR
  9. AI approver session (separate, independent)
     ├─ danger=low + all checks green + auto_merge=true → approve + merge
     └─ otherwise → leaves PR open with comments, status=awaiting_human_merge
```

## Policy: calibration findings vs production findings

- **Calibration (merged PRs):** error findings → auto-create priority bug ticket
  on target repo. Does NOT block anything (already merged).
- **Production (open PRs):** error findings → danger=high → approver refuses
  to merge. Status=awaiting_human_merge.

## Slice 1: Per-ticket AI judge

New activity `judge_ticket` — a single LLM call with structured output.
Sits after CI slice checks pass, before fast-forward. Additional gate, not
a replacement for CI.

Input: ticket, spec body, diff (ticket branch vs spec branch head), CI
results, agent report.

Output: `JudgeResult { coherent: bool, findings: list[Finding], feedback: str }`.

When `coherent=false`, `feedback` becomes the `fix_report` for the next
attempt (same mechanism as CI failure today). Counts as an attempt.

New models: `Finding`, `JudgeResult` in `models.py`.
New activity: `judge_ticket` in `activities/review.py`.
Workflow change: insert judge call between `_poll_ci` and `fast_forward_activity`
in `_run_ticket`.

## Slice 2: Verify phase

New activity `verify_static` — static checks on the spec branch diff:
- Protected paths (extends existing `protected_check`)
- Diff size limits (configurable, defaults: 5000 lines, 50 files)
- No test files deleted
- No new skip/ignore annotations (`#[ignore]`, `pytest.mark.skip`, `xit(`, etc.)

New activity `verify_ci` — poll all checks (backend + frontend) on spec branch
head, regardless of individual ticket `checks` fields.

New model: `VerifyResult { static_ok: bool, static_log: str, ci_state: str, ci_log: str }`.

On failure: status `verify_failed`, log written to `specs/<id>/verify.md`,
no spec PR created/updated.

## Slice 3: Spec-level AI review (two axes)

Two independent single-shot LLM calls, each with structured output:

- `review_standards` — code style, test coverage, error handling, security,
  architecture vs AGENTS.md
- `review_spec` — acceptance criteria met, scope respected, done_when satisfied

Context for each: diff (spec vs main), spec.md, tickets.md, AGENTS.md,
verify results. Nothing else.

New model: `ReviewAxisResult { axis: str, findings: list[Finding], summary: str }`.

Pure function `danger_rating(standards, spec, verify) -> DangerRating` in
`decisions.py`:
- low: no errors on either axis, verify green
- medium: warnings present, or verify had non-blocking issues
- high: any error-severity finding, or verify failed

New model: `DangerRating { level: str, reasons: str }`.

Results posted as a comment on the spec PR.

## Slice 4: AI approver (separate session)

New activity `approve_and_merge` — an independent AI session that reads the
PR diff, spec, tickets, reviewer findings, and CI results, then makes its own
judgment. Not a rubber stamp of the reviewer.

When `auto_merge=true` (workflow input, default `false`) and danger=low and
all checks green: approves and merges the spec PR.

Otherwise: leaves explanatory comments, workflow pauses with status
`awaiting_human_merge`.

Requires GitHub token with merge permission (contents:write on main). The
fine-grained PAT may need updated permissions — flagged for user action.

New model: `ApproverResult { approved: bool, merged: bool, comments: str }`.

## Slice 5: Calibration tooling

Read-only mode for all AI review activities: run against an existing PR
(e.g., PR #9) without posting comments or merging. Results returned as
workflow output for comparison with human review.

New workflow input: `calibration_pr: int | None = None`. When set, all
review/judge/approver activities run in read-only mode against that PR
number instead of the current spec branch.

## Cost estimate

Per spec run (7 tickets, 1 attempt each):
- 7× per-ticket judge calls
- 2× spec review calls (Standards + Spec)
- 1× approver call
- Total: ~10 LLM calls overhead (~EUR 0.20–0.50 at measured rates)

Plus existing coding agent costs (~EUR 0.13/ticket).

## User actions required (outside this repo)

1. Add `spec/**` to `pull_request` branches in fambank `.github/workflows/ci.yml`
   (protected file — user makes this change).
2. Verify the fine-grained PAT has merge permission (contents:write on main)
   before enabling `auto_merge=true`.
3. Fill in the "Human review of PR #9" section in `docs/retro-milestone-1-2.md`
   (already merged) for calibration baseline.

## Calibration bar before enabling auto_merge

3 consecutive spec PRs where:
- AI approver's merge recommendation matched the human's decision
- Per-ticket judge coherence calls matched human assessment
- No false-positive errors on clean PRs (PR #9 baseline: approved as-is, low danger)

## Out of scope (milestone 4+)

- Parallel tickets with disjoint scopes
- GitHub webhook trigger
- Evaluations framework
- Label-gated auto-merge (superseded by AI approver with `auto_merge` flag)
