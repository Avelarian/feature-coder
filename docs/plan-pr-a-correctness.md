# Plan: PR A — correctness fixes (ticket_integrated + structured output)

Goal: fix the two correctness bugs that caused the last spec 002 run to fail.
This PR changes only `Avelarian/feature-coder`; it does not deploy, execute, or push to fambank.

## Context

The last e2e run (execution `40410eca09f75291881a26544496ccf5ae6cf3c2d01658f1bfc1d73f5cd25731`)
failed after ~40 min with three issues:

1. **`ticket_integrated` false positive**: leftover branches `ticket/002-T1-a1` and
   `ticket/002-T2-a1` point to the same commit as `spec/002`. The compare-based check
   returns "identical" → `True`, so T1 was marked as already integrated and the agent
   worked on T2 (violating `blocked_by: [T1]`).

2. **Structured output corruption**: the agent's response had a text preamble
   ("All green: ...") before the JSON, plus garbled CJK characters (`刑事诉讼`).
   `CoderOutput` validation failed.

3. **Investigation result**: `刑事诉讼` is NOT present anywhere in the fambank repo,
   its git history, spec files, or dependency manifests. No CJK characters exist in
   any repo file. This is a **model-side glitch**, not prompt injection from repo
   content. Bug report for Mistral drafted separately (session ID:
   `134976ea-bd88-40b5-a5f4-fd66f15e4aaf`).

## 1. `ticket_integrated` — commit trailer based

### Problem

The current check compares branch heads via the GitHub compare API. When a ticket
branch and the spec branch point to the same commit (leftover from a failed run,
or a branch created but never worked on), the status is "identical" and the
function returns `True` — incorrectly marking the ticket as done.

### Fix

The worker adds a git trailer `Feature-Coder-Ticket: <spec_id>-<ticket_id>` to every
commit it writes via `write_file_changes`. A ticket is done only if a commit with
that trailer is reachable from `spec/<id>`.

**Changes:**

- `write_file_changes` (gitio.py): add the trailer to the commit message.
  The commit message becomes:
  ```
  feature-coder: <spec_id> <ticket_id> attempt <N>

  Feature-Coder-Ticket: <spec_id>-<ticket_id>
  ```
- `ticket_integrated` (gitio.py): replace the compare-based check with:
  1. List commits on `spec/<id>` (via `GET /repos/{repo}/commits?sha=<spec_branch>`)
  2. Check if any commit message contains `Feature-Coder-Ticket: <spec_id>-<ticket_id>`
  3. Return `True` only if found.
- The workflow already checks `blocked_by` via `decisions.ready_ticket()` — this
  is unchanged. The fix ensures `done` is populated correctly.

**Why trailers over branch comparison:**
- Trailers are immutable — they survive branch deletion, force-pushes, merges.
- A fresh branch created from spec has no trailer commits → correctly `False`.
- A ticket whose work was merged (fast-forward or merge commit) has the trailer
  in the spec branch history → correctly `True`.
- Stale branches don't need deletion — they simply have no trailer commits.

**Edge case — fast-forward integration:** When the worker fast-forwards a ticket
branch into spec, the commit (with trailer) becomes reachable from spec. The
trailer check works for both fast-forward and merge-commit integration.

### Tests

- Fresh identical branch (same commit as spec, no trailer): not done
- Branch with a trailer commit merged into spec: done
- Ticket whose blocker isn't done: `ready_ticket` returns `None` (never starts)
- Trailer from a different ticket: not done
- Trailer from a different spec: not done

## 2. Structured output — `StructuredOutputHook` repair turn

### Problem

The SDK's `output_type=` sends the schema to the model and instructs "answer with
raw JSON without text around it." But the model added a text preamble and garbled
characters, producing invalid output. There is no automatic repair.

### Fix

Add `agents.pattern.hook.StructuredOutputHook[CoderOutput]` to the coder agent's
hooks. Per the [Mistral docs](https://docs.mistral.ai/studio/agents/examples/cookbooks/structured-output-hook):

- The hook validates the final response against the Pydantic model
- If invalid, it sends the error back to the agent for correction (up to `max_retries`)
- `on_limit="reject"` fails the turn if still invalid after retries
- `schema_in_prompt=False` since `output_type=` already provides the schema

**Changes:**

- `build_coder_agent` (agent.py): add
  ```python
  StructuredOutputHook[CoderOutput](
      max_retries=2,
      on_limit="reject",
      schema_in_prompt=False,
  )
  ```
  to the hooks list.
- The diff extraction (`SandboxDiffExtractorHook`) is independent — it reads from
  the sandbox via `git status` + `read_file`, not from the JSON response. A corrupted
  report doesn't affect the extracted diff.
- Also add the same hook to review/judge/approver/ticket-reviewer agents (they all
  use `output_type=` and can produce corrupted output).

**Why not constrained decoding:** The Mistral API's `output_type=` already uses
the provider's structured output capability. The docs don't mention a separate
constrained decoding option for the Agents SDK. The `StructuredOutputHook` is the
documented repair mechanism.

**What about the garbled CJK characters:** The `StructuredOutputHook` will catch
invalid JSON (including corrupted characters) and ask the model to repair. If the
model consistently produces corrupted output, the turn fails with `on_limit="reject"`
— a clear infrastructure error, not a silent bad merge. The bug report to Mistral
covers the root cause.

### Tests

- Valid JSON output: passes through unchanged
- Invalid JSON (text preamble): hook sends repair request, model corrects
- Invalid JSON after max_retries: turn fails with `capability_execution_failed`
- Garbled characters in JSON: caught by validation, repair attempted
- Diff extraction independent: corrupted report doesn't affect extracted changes

## 3. Prerequisite: merge fambank PR #12

**Critical:** PR #12 (broaden ticket scopes) is still OPEN on fambank. The scope
fix was only pushed to `spec/002` directly. With PR #33 (read tickets from main),
the next run would read the OLD narrow scopes from main. PR #12 must be merged
before the next e2e run.

## Fambank-specific code flagged (design rule A — not in this PR)

The following hardcoded target-specific values exist and should be moved to
`.feature-coder.yml` in a future PR:

| What | Where | Current value |
|---|---|---|
| Target repo | `constants.py` | `TARGET_REPO = "Avelarian/fambank"` (env: `FAMBANK_REPO`) |
| Base branch | `constants.py` | `BASE_BRANCH = "main"` (env: `FAMBANK_BASE_BRANCH`) |
| Protected paths | `constants.py` | Hardcoded tuple (AGENTS.md, GLOSSARY.md, etc.) |
| Sandbox images | `agent.py` | `rust:1-bookworm`, `node:22-bookworm` |
| Check names | `decisions.py` | `"backend"`, `"frontend"` |
| Project detection | `agent.py` | `project_for_ticket` checks for `"frontend"` in checks |
| Setup script | `agent.py` | `rustup component add rustfmt clippy` for backend |
| Repo URL in prompt | `gitio.py` | `https://github.com/Avelarian/fambank.git` |
| Migration path assumption | coder prompt | `backend/migrations/` vs spec's `backend/src/adapters/postgres/migrations/` |

These are flagged for the generalization roadmap (step 2), not blockers for PR A/B/C.

## Out of scope

- PR B (fambank CI gates) — separate PR, user drafts/approves
- PR C (chain policy: diff checks, human triggers, audit) — separate PR
- Threat model doc — written alongside PR B/C
- Generalization (`.feature-coder.yml`) — roadmap step 2
- Deleting stale branches — not needed with trailer-based check
