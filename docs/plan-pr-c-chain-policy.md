# Plan: PR C — chain policy (diff checks, human triggers, audit)

Goal: add deterministic policy checks and audit logging to the feature-coder chain.
These checks block like a linter — they are the authority, not advisory.

This PR changes only `Avelarian/feature-coder`; it does not deploy, execute, or push to fambank.

## 3. Deterministic diff policy checks (worker, before review)

New module `src/feature_coder/diff_policy.py`. Run by the worker after file
validation (`validate_file_changes`) and before the AI judge. Results are
blocking — a failure means the attempt fails (consumes an attempt, like a
linter failure).

### Checks

| Check | Rule | Blocking? |
|---|---|---|
| Scope | Already covered by `validate_file_changes` | Yes (existing) |
| Protected paths | Already covered by `validate_file_changes` | Yes (existing) |
| Size | Already covered by `max_diff_lines` | Yes (existing) |
| Test integrity | No test file deleted; no `#[skip]`, `#[ignore]`, `xit`, `xdescribe`, `.skip(` added in test files | Yes |
| Non-ASCII | No non-ASCII characters outside UI/i18n string literals | Yes |
| Base64/hex blobs | No strings >200 chars that are valid base64 or hex | Yes |
| Minified/obfuscated | No lines >500 chars; no single-letter variable names in bulk | Yes |

### Implementation

```python
@dataclass
class DiffPolicyResult:
    ok: bool
    violations: list[PolicyViolation]

@dataclass
class PolicyViolation:
    check: str
    path: str
    message: str

def check_diff_policy(changes: list[FileChange], *,
                       allow_non_ascii_paths: tuple[str, ...] = ()) -> DiffPolicyResult:
    """Run deterministic policy checks on file changes. Blocking."""
```

- **Test integrity**: detect test files by path pattern (`tests/`, `*_test.rs`,
  `*.spec.ts`, `*.test.ts`). Flag deletions and skip-marker additions.
- **Non-ASCII**: scan content for characters outside ASCII printable range.
  Allow-list paths matching `allow_non_ascii_paths` (UI/i18n files).
- **Base64/hex**: regex for long base64 (`[A-Za-z0-9+/]{200,}={0,2}`) and hex
  (`[0-9a-fA-F]{200,}`) strings.
- **Minified**: flag lines >500 chars and files where >50% of lines are >200 chars.

### Wiring

Called in `_run_ticket` after `write_file_changes_activity` and before
`judge_ticket`. On failure, the attempt is treated as a code failure (fix mode
on next attempt).

## 4. Rare human triggers (deterministic only)

New module `src/feature_coder/human_triggers.py`. Evaluated by the worker after
diff policy checks. A match means: no auto-merge, PR labelled `needs-human`.

### Triggers

| Trigger | Detection | Rationale |
|---|---|---|
| Dependency manifests | Path matches `Cargo.toml`, `Cargo.lock`, `package.json`, `package-lock.json` | Supply chain risk |
| CI/build/deploy config | Path matches `.github/workflows/`, `.gitlab-ci.yml`, `Dockerfile`, `docker-compose.yml`, `*.tf` | Infrastructure risk |
| Destructive migrations | SQL content matches `DROP`, `TRUNCATE`, `ALTER ... DROP`, column type change | Data loss risk |
| Protected path touched | Already blocked by diff policy — this is a second signal | Defense in depth |

### Implementation

```python
@dataclass
class HumanTriggerResult:
    triggered: bool
    triggers: list[str]

def check_human_triggers(changes: list[FileChange]) -> HumanTriggerResult:
    """Evaluate deterministic human-trigger rules. Non-blocking for the attempt,
    but blocks auto-merge."""
```

### Wiring

- Evaluated in `_run_ticket` after diff policy checks.
- Result stored in `TicketResult` and passed to the approver.
- The approver activity checks: if `human_triggers.triggered` → do not auto-merge,
  label PR `needs-human`.
- `needs-human` rate tracked per spec in the result.

## 5. Audit logging

### Path access audit

The `SandboxDiffExtractorHook` already reads files from the sandbox. Extend it
to log every path read (no content). The `ToolLoggingHook` already logs tool
calls — extend to log file paths for `read_file`, `write_file`, `edit`.

New log format:
```
audit: path_access operation=read path=backend/src/domain/category.rs session=<id>
audit: path_access operation=write path=backend/src/domain/category.rs session=<id>
```

### Merge decision audit

Every merge decision (approver activity) logs:
```
audit: merge_decision pr=<n> danger=<rating> gates=<pass/fail> triggers=<list> 
       decision=<merge|needs-human|blocked> reviewer=<ai|human>
```

### Implementation

- Extend `ToolLoggingHook` to capture file paths from tool call arguments.
- Add audit log entries in `approve_and_merge_activity`.
- All audit logs go through the existing `logger` — no new infrastructure.

## Files changed

| File | Change |
|---|---|
| `src/feature_coder/diff_policy.py` | NEW — deterministic diff policy checks |
| `src/feature_coder/human_triggers.py` | NEW — human trigger evaluation |
| `src/feature_coder/workflows/feature_coder.py` | Wire diff policy + human triggers into `_run_ticket` |
| `src/feature_coder/gitio.py` | Pass trigger results to approver; audit merge decisions |
| `src/feature_coder/agent_hooks.py` | Extend `ToolLoggingHook` for path audit |
| `src/feature_coder/models.py` | Add `DiffPolicyResult`, `HumanTriggerResult`, `PolicyViolation` |
| `tests/test_diff_policy.py` | NEW — policy check tests |
| `tests/test_human_triggers.py` | NEW — trigger tests |
| `tests/test_workflow.py` | Update FakeBackend for new activities |

## Tests

- Diff policy: test deletion detected, skip marker detected, non-ASCII detected,
  base64 blob detected, minified line detected, clean diff passes
- Human triggers: Cargo.toml change triggers, CI config change triggers,
  DROP TABLE in migration triggers, clean diff doesn't trigger
- Audit: path access logged, merge decision logged with all fields
- Workflow: diff policy failure blocks attempt, human trigger prevents auto-merge

## Out of scope

- `.feature-coder.yml` generalization (roadmap step 2)
- MCP entry point threat model (covered in threat-model.md)
- SonarQube integration (PR B, optional)
