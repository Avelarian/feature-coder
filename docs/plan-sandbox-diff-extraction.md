# Plan: Sandbox diff extraction

Goal: fix the T1 failure where the coding agent's final JSON response (37,626 output
tokens of Rust code) was too large to validate as `CoderOutput`. The agent will edit
files directly in its sandbox; the worker extracts the diff from the sandbox after
the agent turn instead of parsing file contents from the LLM response.

This PR changes only `Avelarian/feature-coder`; it does not deploy, execute, resume,
or push to fambank.

## Context

- T1 (Category domain + repository + migration + seed + tests) failed with
  `RuntimeError: coder agent did not return structured output` at
  `src/feature_coder/gitio.py:782`. The agent produced 37,626 output tokens in its
  final LLM call (EUR 0.315 cumulative). The JSON was too large and did not validate.
- The idempotency key fix (PR #31) is deployed and working — ticket review passed.

## Mistral Docs findings (verified)

- `HookCallbackContext` (regular `agents.Hook`) exposes `ctx.sandbox` with
  `execute(command, cwd, timeout_seconds, env) -> SandboxExecutionResult` and
  `read_file(path, max_bytes=1MiB) -> bytes`. Same API as `SandboxHook` contexts.
- `post_agent_turn` runs once per `agent.run()` call (after the full turn, all
  iterations), with `ctx.sandbox` available. The sandbox is still alive because we
  use `idempotency_key=` (session stays open until explicitly cancelled).
- Hook methods run in the same process for local runs. `PrivateAttr` can hold a
  shared tracker object (same pattern as existing `SessionTrackerHook`).
- **No contradiction** with project instructions. The docs fully support this approach.

References:
- https://docs.mistral.ai/studio/agents/reference/hooks-and-contexts
- https://docs.mistral.ai/studio/agents/learn/environment/sandbox-hooks
- https://docs.mistral.ai/studio/agents/learn/where-it-runs/session-lifecycle

## 1. `CoderOutput` schema change

Remove `changes: list[CoderFileChange]` from `CoderOutput`. The schema becomes:

```python
class CoderOutput(BaseModel):
    report: str
    questions: str = ""
    infrastructure_error: str = ""
```

`CoderFileChange` is removed (no longer needed). `FileChange` (the internal model)
is unchanged — it is now populated from sandbox extraction, not from LLM output.

## 2. Sandbox diff extraction hook

New file `src/feature_coder/sandbox_diff.py`:

- `SandboxDiffExtractor`: plain class holding `changes: list[FileChange]`,
  `error: str | None`, and `extracted: bool`. Shared between hook and caller via
  `PrivateAttr`.
- `SandboxDiffExtractorHook(agents.Hook)`: `post_agent_turn` method that:
  1. Runs `git status --porcelain -z` in `/workspace/fambank` via `ctx.sandbox.execute()`
  2. Parses `-z` output: `XY path\0` for changed files, `XY old\0new\0` for renames
  3. For each created/modified file: `ctx.sandbox.read_file(path)` → UTF-8 decode
  4. For deleted files: `FileChange(path, content=None)`
  5. For renamed files: delete old path + create new path
  6. Binary files (UTF-8 decode failure): fail loudly with clear error
  7. Stores results in the extractor; sets `error` on failure
- Returns `PostAgentTurnHookAccept()` (does not modify the answer).

## 3. Wire into `build_coder_agent`

`src/feature_coder/agent.py`:
- `build_coder_agent` accepts a new `diff_extractor: SandboxDiffExtractor | None` param
- When provided, adds `SandboxDiffExtractorHook(diff_extractor)` to the hooks list
- Update `BASE_INSTRUCTIONS`: "Edit files in place using your file tools. Do not
  paste file contents in your answer — the worker reads changes from the sandbox."

## 4. Update `run_agent_in_sandbox`

`src/feature_coder/gitio.py`:
- Create `SandboxDiffExtractor` before `agent.run()`
- Pass it to `build_coder_agent`
- After `agent.run()` returns and `CoderOutput` validates:
  - If `output.infrastructure_error`: return as before (no extraction needed)
  - If extractor.error: return `AgentRunResult` with `infrastructure_error=extractor.error`
    (extraction failure = infra error, no attempt consumed)
  - If extractor has zero changes and no questions: return code failure with clear
    message ("agent produced no file changes and no questions")
  - Otherwise: build `AgentRunResult` with `changes` from the extractor
- The existing `finally` block (session cleanup) is unchanged.

## 5. Update `_coder_prompt`

`src/feature_coder/gitio.py`:
- Remove the "When done, answer with the CoderOutput JSON: changes = ..." section
- Replace with: "Edit files in place using your file tools. When done, answer with
  the CoderOutput JSON: report = what you did and test results, questions = spec
  ambiguity questions else \"\", infrastructure_error = sandbox/tool failures else \"\"."
- Keep all other rules (TDD, protected paths, no commit/push, etc.)

## 6. Existing pipeline unchanged

After extraction, everything downstream is identical:
- `validate_file_changes` (UTF-8, path traversal, ticket scope, protected paths)
- `max_changed_lines` check
- Atomic Git Data API commit via `write_file_changes`
- Worker-written SHA verification
- Idempotency via `feature-coder-write/{spec_id}/{ticket_id}/a{attempt}`

## 7. Error handling

| Case | Behavior |
|---|---|
| Extraction fails (git error, read error) | `infrastructure_error` — no attempt consumed |
| Binary file (UTF-8 decode fails) | `infrastructure_error` with clear message |
| Empty diff + no questions | Code failure: "agent produced no changes" — consumes attempt |
| Empty diff + questions | Return questions, no changes — workflow handles as before |
| Agent infra error during turn | `infrastructure_error` as before — no extraction |

## 8. Tests

New file `tests/test_sandbox_diff.py`:
- Create: new file appears in `git status`, content read correctly
- Modify: existing file changed, new content read
- Delete: file removed, `FileChange(path, None)` produced
- Rename: old path deleted + new path created
- Binary: non-UTF-8 file → extraction error
- Out-of-scope: file outside ticket scope → caught by existing `validate_file_changes`
- Empty diff: no changes + no questions → code failure message
- Extraction failure: `git status` fails → `infrastructure_error`
- Retry idempotency: same idempotency key → same result (no double extraction)

Update existing tests:
- `tests/test_agent.py`: `build_coder_agent` accepts `diff_extractor` param
- `tests/test_review.py`: no changes needed (review agents don't use sandbox)
- `tests/test_workflow.py`: mock `run_ticket` returns `AgentRunResult` with changes
  from extractor (same interface, different source)
- `tests/test_gitio.py`: `run_agent_in_sandbox` tests updated for new flow

## 9. Separate small PR: read tickets from main

- Change `read_tickets` call in workflow from `spec_branch` to `BASE_BRANCH`
- Rationale: spec branch can be stale from previous runs; main is the source of truth
- No more direct pushes to spec branches needed
- `auto_merge` already defaults to `False` — confirmed. Calibration hardcodes `False`.
  Next e2e run will use `auto_merge: false`.

## 10. Cost reporting

After the next e2e run, report:
- T1 output tokens before: 37,626 (final LLM call, invalid JSON)
- T1 output tokens after: measured from the new run's logs
- Expected: dramatic reduction since file contents no longer pass through the LLM

## Out of scope

- Splitting T1 into smaller tickets (only if this fix doesn't resolve the size issue)
- Changing the review/judge/approver agents (they don't use sandboxes)
- Changing the verify phase or CI polling
