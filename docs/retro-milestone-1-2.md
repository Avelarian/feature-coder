# Retro: milestones 1–2 and stability (spec 001)

Scope: milestone 1 (retro in `retro-milestone-1.md`), milestone 2 (T1–T7 on
`spec/001`), the stability PR (#18), and the completed spec 001 run on
`Avelarian/fambank` (PR #9, merged 2026-12-22, merge commit `411c489`).

## Measurements

| Ticket | Attempts | Duration | Metered cost (EUR) | Human interventions | Incidents |
| --- | --- | --- | --- | --- | --- |
| T1–T3 | see retro-milestone-1 | — | unmetered (pre-stability) | — | sandbox infra flakiness |
| T4 | 1 (after recovery) | see execution logs | unmetered (pre-stability) | 1 (manual PR into spec/001) | integration 422: ticket branch based on stale spec head |
| T5 | 1 | ~1h47 | unmetered (reported 0, wrong) | 1 (manual `resume`) | model stream ended without finishing; heartbeat timeout; infra retry created a new session; finished result paused before being written; 4 infra retries consumed while CI was pending |
| T6 | 1 | 11m06s | 0.1234 | 0 | none |
| T7 | 1 | 35m57s | 0.1410 | 0 | 29m17s gap between last tool call (17:43:42Z) and session cleanup (18:12:59Z); cause unknown (see below) |

Metered total (T6+T7): EUR 0.2644. Pre-stability usage (T1–T5) was never
metered and cannot be reconstructed.

**Autonomy trend:** T4 and T5 each needed one manual intervention; T6 and T7
ran clean with zero. The stability fixes (PR #18) eliminated the failure modes
that previously required human rescue.

## Milestone 2 incidents fixed before PR #18

Four incidents were found and fixed during milestone 2, before the stability
PR consolidated the remaining issues:

1. **`file_system` helper failing on Python 3.11 in official images.**
   The SDK's file-system helper uses Python 3.12 syntax, but the official
   `rust:1-bookworm` and `node:22-bookworm` images ship Python 3.11. Fix:
   conditional Python 3.12 setup in `SANDBOX_PYTHON_SETUP` — installs pinned
   `uv` and Python 3.12.16 only when the image's Python is older than 3.12.
   Images already providing 3.12+ skip the download.

2. **Agent infra error routed to `questions.md` and the `answers` signal.**
   An infrastructure failure from the agent was incorrectly treated as a spec
   ambiguity, pausing the run and waiting for human answers. Fix: agent-reported
   infrastructure failures now set `infrastructure_error` in the structured
   output and follow the infra backoff path, never the questions path.

3. **Empty T4 attempt branch mistaken for integrated work (PR #16).**
   A setup-only ticket branch identical to `main` was detected as "integrated"
   because it had `ahead_by: 0`. Fix: prevent setup-only branches identical to
   `main` from being treated as integrated while their spec is unmerged;
   preserve detection for real attempt branches behind `main`.

4. **Stale attempt base causing integration 422 (PR #17).**
   A ticket branch based on a stale `spec/001` head produced a non-fast-forward
   422 on integration. Fix: prepare every attempt from the current `spec/<id>`
   head (fast-forward empty behind branches, reuse current-base branches,
   preserve diverged branches); turn non-fast-forward 422 into
   `integration_diverged` with both SHAs reported.

## What the stability PR (#18) changed, and why

Each fix maps to a specific incident from the T4–T5 runs:

- **PostLlmCall token metering** (`costing.py`, `agent_hooks.py`): T5 reported
  0 EUR despite ~1h47 of model usage. Usage is now accumulated from
  `agents.TokenUsage` in a `PostLlmCall` hook, priced per model in
  API-equivalent EUR. Unknown models and missing/zero usage fail loudly.
- **Heartbeat cost recovery**: on activity timeout or retry, the workflow
  recovers Temporal's `last_heartbeat_details` or usage serialized in
  activity-error details, so failed attempts still count toward the cap.
- **CI polling on a workflow timer**: T5 burned 4 infra retries while CI was
  simply pending. Pending/missing checks now wait on a timer and consume no
  infra retries. CI has its own timeout (default 30 min).
- **Background heartbeats + immediate first heartbeat**: T5's heartbeat
  timeout killed a healthy but quiet activity. Long activities now emit an
  immediate heartbeat and 30s background heartbeats (90s timeout).
- **Finished results preserved**: the 60-minute ticket deadline now stops only
  new branches/attempts/sessions. A returned agent result is always written,
  checked, and integrated even after deadline expiry. (T5's finished result
  was paused before being written.)
- **Session cleanup on every exit**: all exit paths cancel the agent session
  and log its ID and final status.
- **Content-free tool-call logging**: one log line per completed tool call
  (name, duration, ok/error). No file contents or secrets in logs.
- **Cumulative PR cost history**: the spec PR body lists all integrated
  tickets and keeps one cost-ledger entry per workflow execution ID,
  idempotent on retries. Pre-stability usage is labeled unmetered.

## Cost observations and cap recommendation

The metered sample is **two small tickets** (T6: EUR 0.1234, T7: EUR 0.1410).
T5 was never metered and its true cost is unknown. This is too thin a sample
to justify changing the default run cap, so **the default 2.0 EUR run cap
stays as-is**.

**Proposal: add a per-ticket cap of EUR 0.50 on top of the run cap.** A single
ticket costing more than ~4x the observed small-ticket average likely indicates
a runaway loop or an unexpectedly large scope. This would catch such cases
early without constraining legitimate large tickets (the cap is configurable).
Recalibrate both caps after spec 002 provides more data points.

## Human review of PR #9

<!-- Calibration data for the milestone 3 AI reviewer. Fill in your own
     review findings for fambank PR #9 ("[001] Family bank core: auth and
     transactions"). The milestone 3 reviewer will be run read-only against
     this same PR and its findings compared against yours. -->

Reviewer: @Avelarian
Findings:
- <!-- your findings here -->

Danger rating (low/medium/high): <!-- your rating -->

## What is still fragile

1. **T7 29-minute gap — cause unknown.** Between the last tool call
   (17:43:42Z) and session cleanup (18:12:59Z) there are no stdout logs.
   `UsageMeterHook` publishes usage via Temporal heartbeats, not stdout.
   Temporal retains **only the last heartbeat details** — there is no
   heartbeat history — so heartbeat data cannot explain what happened during
   the gap. The final LLM stream (generating the structured file-change
   payload) is the prime suspect but this is inference, not evidence.
   **Fix: a per-LLM-call stdout log line** in `UsageMeterHook.post_llm_call`
   (model, input/output tokens, duration, cumulative EUR — no content). This
   is delivered as a separate PR alongside this retro.

2. **Pre-stability usage is unmetered and unreconstructable.** T1–T5 costs
   are unknown. Any future cost-cap calibration must account for this gap.

3. **Sandbox infrastructure flakiness** (from milestone 1 retro) has not
   recurred in T6–T7 but the retry backoff (5x, capped at 60s) can still
   stall a run for minutes during an infra incident.

4. **No run timeline observability.** Even with tool-call logs and the new
   per-LLM-call logs, we cannot yet distinguish "long final model stream"
   from "SDK-internal wait" or "agent inactivity" without correlation IDs
   spanning the full activity timeline.

## Stale branches (manual cleanup, by human only)

Agents never delete branches. The following merged branches are safe to delete
manually:

### fambank (merged into `main`)

- `chore/ci-actions`
- `spec/001`
- `spec/001-reconciled`
- `ticket/001-T1-a1`
- `ticket/001-T1-a2`
- `ticket/001-T2-a2`
- `ticket/001-T3-a1`
- `ticket/001-T4-a1`
- `ticket/001-T5-a1`
- `ticket/001-T6-a1`
- `ticket/001-T7-a1`

### feature-coder (merged into `main`)

- `vibe/agent-infra-classification-77e1b6`
- `vibe/attempt-base-divergence-77e1b6`
- `vibe/sandbox-python-bootstrap-77e1b6`
- `vibe/stability-529174`
- `vibe/ticket-integration-guard-77e1b6`

Branches **not** merged and therefore **not** safe to delete without review:

- fambank: `archive/spec-001-v1`, `chore/frontend-scaffold`, `ticket/001-T1-a3`,
  `ticket/001-T2-a1`, `vibe/step2-enforceable-tickets-f0a9bd`
- feature-coder: `carrier/fambank-T1`, `vibe/atomic-file-changes-77e1b6`,
  `vibe/coding-only-agent-77e1b6`, `vibe/diagnostic-a-network-77e1b6`,
  `vibe/diagnostic-b-77e1b6`, `vibe/filesystem-diagnostic-77e1b6`,
  `vibe/fix-ticket-integrated-f0a9bd`, `vibe/milestone-1-7ec272`,
  `vibe/sandbox-diagnostic-f0a9bd` (open PR #7, marked DO NOT MERGE),
  `vibe/sandbox-python-diagnostic-77e1b6`, `vibe/step1-fail-loud-rest-f0a9bd`,
  `vibe/step2-ci-checks-7ec272`, `vibe/step2-enforceable-tickets-f0a9bd`,
  `vibe/step2-infra-checks-f0a9bd`

## Recommendations (not yet scheduled)

- Add per-ticket cost cap (proposal: EUR 0.50) on top of the run cap;
  recalibrate after spec 002.
- Consider automated stale-branch detection (report-only; deletion stays manual).
- Add correlation IDs spanning the full activity timeline for run observability.
