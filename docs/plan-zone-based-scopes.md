# Plan: Zone-Based Scopes — Separate Security Boundary from Ticket Focus

## Problem

Ticket scopes are hand-written glob patterns that serve two conflicting purposes:
1. **Security boundary** — limit what the agent can modify (blocking)
2. **Ticket focus** — guide the agent to relevant files (advisory)

Hand-written scopes are wrong in practice (3 failures on spec 002), and each failure
costs 30-70 minutes. Broadening scopes reactively erodes the security boundary.

## Direction (user-mandated)

Restructure: separate the security boundary (deterministic, repo-level, blocking)
from ticket focus (advisory). Zones are defined once per repo in `.feature-coder.yml`.
Tickets reference a zone; their scope globs become advisory ("scope drift" is reported,
not blocked).

## Architecture

### 1. `.feature-coder.yml` (target repo)

New config file in the target repo root. Read by the worker at spec load time.

```yaml
# Security boundary — always blocking, checked at write time via guardrail
deny:
  - AGENTS.md
  - GLOSSARY.md
  - docs/adr/
  - .agents/
  - .github/workflows/
  - .gitlab-ci.yml
  - .env
  - "**/secrets/**"

# Allowed but blocks auto-merge (extends existing human_triggers.py)
human_trigger:
  - "**/Cargo.toml"
  - "**/Cargo.lock"
  - "**/package.json"
  - "**/package-lock.json"
  - "**/migrations/**"  # destructive SQL detection stays in human_triggers.py

# Zones — a write outside every zone is blocking
zones:
  backend-feature:
    - backend/src/**
    - backend/tests/**
    - backend/migrations/**
  backend-api:
    - backend/src/**
    - backend/tests/**
    - backend/migrations/**
  frontend-feature:
    - frontend/src/**
    - frontend/tests/**
```

### 2. Ticket format change

Tickets reference a zone instead of (or in addition to) inline scope globs:

```yaml
## T3: Category management REST endpoints
- zone: backend-api           # NEW: references a zone from .feature-coder.yml
- scope: backend/src/adapters/http/**, backend/src/application/**  # ADVISORY now
- blocked_by: [T1, T2]
- requires_new_file: backend/src/adapters/http/categories.rs  # NEW: deterministic assertion
- done_when: ...
```

- `zone` (required): names a zone from `.feature-coder.yml`. Determines the blocking boundary.
- `scope` (optional, advisory): glob patterns for focus guidance. Writes outside scope
  but inside the zone are accepted and reported as "scope drift".
- `requires_new_file` (optional, list): glob patterns for files that must appear as
  new files in the diff. Checked deterministically before verify. Clear retry message.

### 3. Zone guardrail (fail fast at write time)

New `ZoneGuardrail(agents.Hook)` added to the coder agent's `guardrails=` parameter.
Uses the SDK's `pre_tool_call` hook point (confirmed in SDK docs — guardrails run
before any hook or tool, and `agents.skip(reason)` blocks the call with the reason
returned to the model).

```python
class ZoneGuardrail(agents.Hook):
    """Block file writes outside zones and in deny paths, at tool-call time."""
    
    def __init__(self, zones: list[str], deny: list[str]) -> None: ...
    
    async def pre_tool_call(self, ctx, call):
        # Extract file paths from tool arguments:
        # - file_system.write_file: call.arguments["path"]
        # - file_system.edit: call.arguments["path"]
        # - file_system.bash: parse command for file paths (best-effort)
        for path in extracted_paths:
            if matches_any(path, deny):
                return agents.skip(f"path denied: {path} is in a deny-listed path")
            if not matches_any(path, zones):
                return agents.skip(f"path denied: {path} is outside all zones")
        return None  # allow
```

The guardrail is constructed per-ticket with the ticket's zone patterns + repo deny list.
It runs inside the sandbox agent session, so the model gets immediate feedback
("path denied: ...") and can adjust its approach without wasting a full attempt.

**Fallback**: If `pre_tool_call` doesn't catch all write paths (e.g., bash commands
that write files indirectly), the existing post-hoc `validate_file_changes` still runs
as a second layer. The guardrail is fail-fast, not the only control.

### 4. Advisory scope + drift reporting

`validate_file_changes()` changes behavior:

- **Deny paths**: still blocking (checked first)
- **Zone membership**: still blocking (write outside every zone → error)
- **Ticket scope**: now advisory. In-zone writes outside scope are accepted.
  Out-of-scope files are collected as `scope_drift: list[str]` in the result.

Scope drift is:
- Included in the PR body evidence section
- Passed to the AI review input (reviewer sees what drifted)
- Counted per spec (`scope_drift_count` in the run result)
- Logged via audit logger

### 5. Deterministic done_when assertions

New `requires_new_file` field on tickets. After diff extraction, before verify:

```python
def check_required_files(changes: list[FileChange], required: list[str]) -> list[str]:
    """Return list of unmatched required patterns."""
    new_files = [c.path for c in changes if c.content is not None]
    missing = []
    for pattern in required:
        if not any(fnmatch(path, pattern) for path in new_files):
            missing.append(pattern)
    return missing
```

If missing files are detected, the attempt fails with a clear message:
"Required new file not created: backend/migrations/*.sql. Your done_when requires
a new migration file. Create it before finishing."

This catches T2 attempt 1's failure (no migration file) deterministically, without
waiting for CI or AI review.

### 6. Coder prompt update

`BASE_INSTRUCTIONS` gains repo conventions section (injected per-repo from
`.feature-coder.yml` or defaults):

```
Repo conventions:
- Module registration: new modules must be registered in the parent mod.rs
- Migrations live in backend/migrations/ (not behind src/)
- Test adapters: backend/src/adapters/memory.rs provides in-memory implementations
- Your zone allows: {zone_patterns}
- Files outside your zone will be blocked at write time.
```

This is a complement to the guardrail, not a control. It reduces the number of
blocked write attempts by telling the agent the rules upfront.

## Implementation Steps

### Slice 1: `.feature-coder.yml` parsing + zone model
- `src/feature_coder/repo_config.py`: load/parse `.feature-coder.yml` from target repo
- `RepoConfig` model: `deny`, `human_trigger`, `zones: dict[str, list[str]]`
- Fallback to hardcoded defaults when file is absent (backward compat)
- Tests: parse valid config, handle missing file, handle invalid YAML

### Slice 2: Zone guardrail
- `src/feature_coder/zone_guardrail.py`: `ZoneGuardrail(agents.Hook)` with `pre_tool_call`
- Path extraction from `file_system.write_file`, `file_system.edit`, `file_system.bash` args
- Wire into `build_coder_agent()` via `guardrails=` parameter
- Tests: deny path blocked, out-of-zone blocked, in-zone allowed, bash path extraction

### Slice 3: Advisory scope + drift reporting
- Modify `validate_file_changes()`: zone check blocking, scope check advisory
- Add `scope_drift` to `AgentRunResult` / `TicketResult`
- Include drift in PR body and AI review input
- Add `scope_drift_count` to spec run result
- Tests: in-zone drift accepted and reported, out-of-zone still blocked, deny still blocked

### Slice 4: Deterministic done_when assertions
- Add `requires_new_file` to `Ticket` model and parsing
- `check_required_files()` in `file_changes.py` or new module
- Wire into workflow after diff extraction, before verify
- Tests: missing required file caught, clear error message, present file passes

### Slice 5: Coder prompt + ticket format update
- Update `BASE_INSTRUCTIONS` with repo conventions section
- Update `parsing.py` to parse `zone:` and `requires_new_file:` fields
- Update `specs/002/tickets.md` T3-T6 to use zones
- Update ticket review prompt to check zone references
- Tests: parsing new fields, prompt includes conventions

### Slice 6: Update specs/002/tickets.md + resume
- Update T3-T6 on fambank to use zones
- PR, merge, resume T3 from existing attempt

## Test Summary

| Test | Slice |
|------|-------|
| Config parsing: valid, missing, invalid YAML | 1 |
| Guardrail: deny blocked at write time | 2 |
| Guardrail: out-of-zone blocked at write time | 2 |
| Guardrail: in-zone allowed | 2 |
| In-zone drift accepted and reported | 3 |
| Out-of-zone blocked (post-hoc, second layer) | 3 |
| Deny blocked (post-hoc, second layer) | 3 |
| Missing required file caught before verify | 4 |
| Required file present passes | 4 |
| Ticket parsing: zone + requires_new_file | 5 |

## Backward Compatibility

- Tickets without `zone:` fall back to treating `scope:` as the zone (current behavior)
- Repos without `.feature-coder.yml` use hardcoded defaults (current PROTECTED_PATHS)
- Existing `human_triggers.py` patterns are merged with config-file patterns
- `validate_file_changes()` signature unchanged; behavior change is internal

## Out of Scope

- Removing hardcoded `TARGET_REPO`, `BASE_BRANCH` (roadmap step 2, separate PR)
- MCP front door threat model updates (roadmap step 3)
- Coverage gates (deferred from PR B)
