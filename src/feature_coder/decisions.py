"""Pure decision logic for the chain. No I/O, no SDK imports."""

from __future__ import annotations

from collections.abc import Sequence

from .constants import MAX_ATTEMPTS as MAX_ATTEMPTS
from .constants import PROTECTED_PATHS
from .models import (
    CheckRun,
    CheckStatus,
    DangerRating,
    DiffFileInfo,
    ReviewAxisResult,
    SubTicket,
    Ticket,
    VerifyResult,
)

DEFAULT_CAP_EUR = 2.0
DEFAULT_TICKET_CAP_EUR = 0.60
RUN_CAP_OVERHEAD_FACTOR = 1.2
CI_POLL_SECONDS = 60
CI_TIMEOUT_SECONDS = 30 * 60
MAX_CONSECUTIVE_INFRA_FAILURES = 5
INFRA_BACKOFF_BASE_SECONDS = 5
INFRA_BACKOFF_CAP_SECONDS = 60
TICKET_TIMEOUT_MINUTES = 60
HEARTBEAT_INTERVAL_SECONDS: float = 30.0
HEARTBEAT_TIMEOUT_SECONDS: float = 90.0
DEFAULT_MAX_DIFF_LINES = 5000
DEFAULT_MAX_DIFF_FILES = 50

_TEST_FILE_PATTERNS = (
    "_test.rs",
    ".test.ts",
    ".spec.ts",
    ".test.tsx",
    ".spec.tsx",
    "_test.py",
    "test_",
)

_SKIP_PATTERNS = (
    "#[ignore]",
    "#[skip]",
    "pytest.mark.skip",
    "pytest.mark.xfail",
    "xit(",
    "xdescribe(",
    ".skip(",
    "tskip(",
    "fit(",
    "fdescribe(",
)


def is_test_file(path: str) -> bool:
    """Detect test files by common patterns across stacks."""
    name = path.rsplit("/", 1)[-1]
    if "/tests/" in path or path.startswith("tests/"):
        return True
    return any(name.endswith(p) or name.startswith(p) for p in _TEST_FILE_PATTERNS)


def has_skip_annotation(line: str) -> bool:
    """Detect skip/ignore/focus annotations in a source line."""
    stripped = line.strip()
    return any(pattern in stripped for pattern in _SKIP_PATTERNS)


def evaluate_static_checks(
    files: Sequence[DiffFileInfo],
    *,
    max_lines: int = DEFAULT_MAX_DIFF_LINES,
    max_files: int = DEFAULT_MAX_DIFF_FILES,
) -> tuple[bool, str]:
    """Evaluate all static checks on a diff. Returns (ok, log)."""
    issues: list[str] = []

    filenames = [f.filename for f in files]
    for protected in PROTECTED_PATHS:
        for filename in filenames:
            if filename == protected or filename.startswith(protected):
                issues.append(f"protected path modified: {filename}")

    total_lines = sum(f.additions + f.deletions for f in files)
    if total_lines > max_lines:
        issues.append(f"diff too large: {total_lines} lines > {max_lines} max")
    if len(files) > max_files:
        issues.append(f"too many files: {len(files)} > {max_files} max")

    for f in files:
        if f.status == "removed" and is_test_file(f.filename):
            issues.append(f"test file deleted: {f.filename}")

    for f in files:
        if not f.patch:
            continue
        for line in f.patch.split("\n"):
            if line.startswith("+") and not line.startswith("+++"):
                added = line[1:]
                if has_skip_annotation(added):
                    issues.append(f"skip annotation added in {f.filename}: {added.strip()[:80]}")

    return (len(issues) == 0, "\n".join(issues))


def check_outcome(state: str) -> str:
    """Map a CI check state to 'ok' | 'code_failure' | 'infra'."""
    if state == "green":
        return "ok"
    if state == "red":
        return "code_failure"
    return "infra"  # pending/missing/timeout: no verdict from CI = infra


def infra_backoff_seconds(
    consecutive_failures: int, base_seconds: int = INFRA_BACKOFF_BASE_SECONDS
) -> int:
    if consecutive_failures < 1:
        raise ValueError("consecutive_failures must be positive")
    return min(
        INFRA_BACKOFF_CAP_SECONDS,
        base_seconds * 2 ** (consecutive_failures - 1),
    )


def required_checks(ticket: Ticket) -> tuple[str, ...]:
    return ticket.checks if ticket.checks is not None else ("backend",)


def evaluate_checks(runs: Sequence[CheckRun], required: tuple[str, ...]) -> CheckStatus:
    latest: dict[str, CheckRun] = {}
    for run in runs:
        current = latest.get(run.name)
        if current is None or (run.started_at, run.id) > (current.started_at, current.id):
            latest[run.name] = run

    missing = [name for name in required if name not in latest]
    if missing:
        return CheckStatus(state="missing", log=f"missing required checks: {', '.join(missing)}")

    selected = [latest[name] for name in required]
    pending = [run.name for run in selected if run.status != "completed"]
    if pending:
        return CheckStatus(state="pending", log=f"pending required checks: {', '.join(pending)}")

    successful = {"success", "skipped", "neutral"}
    failed = [run for run in selected if run.conclusion not in successful]
    ignored = [
        run
        for name, run in latest.items()
        if name not in required and run.status == "completed" and run.conclusion not in successful
    ]
    lines = [
        f"required check {run.name}: {run.conclusion or 'unknown'}\n{run.log}".rstrip()
        for run in failed
    ]
    for run in ignored:
        message = f"non-required check {run.name}: {run.conclusion or 'unknown'} (ignored)"
        lines.append(f"{message}\n{run.log}".rstrip())
    return CheckStatus(
        state="red" if failed else "green",
        log="\n".join(lines)[:4000],
    )


def validate_max_tickets(max_tickets: int | None) -> None:
    if max_tickets is not None and max_tickets < 1:
        raise ValueError("max_tickets must be positive")


def validate_ci_timeout_seconds(ci_timeout_seconds: int) -> None:
    if ci_timeout_seconds < 1:
        raise ValueError("ci_timeout_seconds must be positive")


def is_capped(spent_eur: float, cap_eur: float) -> bool:
    return spent_eur >= cap_eur


def default_run_cap_eur(ticket_count: int, ticket_cap_eur: float) -> float:
    """Default run cap: tickets x per-ticket cap + overhead for review calls."""
    return ticket_count * ticket_cap_eur * RUN_CAP_OVERHEAD_FACTOR


def next_action(checks_ok: bool, attempts_used: int) -> str:
    """After a slice check: 'next' (green), 'fix' (retry in fix mode), 'blocked'."""
    if checks_ok:
        return "next"
    if attempts_used >= MAX_ATTEMPTS:
        return "blocked"
    return "fix"


def validate_no_cycles(tickets: list[Ticket]) -> None:
    state: dict[str, int] = {t.id: 0 for t in tickets}  # 0=unvisited, 1=in stack, 2=done
    by_id = {t.id: t for t in tickets}

    def visit(tid: str, stack: tuple[str, ...]) -> None:
        if state[tid] == 2:
            return
        if state[tid] == 1:
            cycle = " -> ".join(stack + (tid,))
            raise ValueError(f"blocked_by cycle detected: {cycle}")
        state[tid] = 1
        for dep in by_id[tid].blocked_by:
            visit(dep, stack + (tid,))
        state[tid] = 2

    for t in tickets:
        visit(t.id, ())


def ready_ticket(tickets: list[Ticket], done: set[str]) -> Ticket | None:
    """First ticket (in file order) whose dependencies are all done. None if stuck/empty."""
    for t in tickets:
        if t.id in done:
            continue
        if all(dep in done for dep in t.blocked_by):
            return t
    return None


def remaining(tickets: list[Ticket], done: set[str]) -> list[Ticket]:
    return [t for t in tickets if t.id not in done]


MAX_SPLIT_SUBTICKETS = 3


def apply_split(
    tickets: list[Ticket],
    ticket_id: str,
    sub_tickets: Sequence[SubTicket],
    already_split: set[str],
) -> tuple[list[Ticket], str]:
    """Replace a ticket with sub-tickets in the dependency graph.

    Returns (new_tickets, error_message). On error, new_tickets is unchanged.

    Rules:
    - Max 1 split per original ticket (tracked in already_split)
    - Max MAX_SPLIT_SUBTICKETS sub-tickets
    - Sub-ticket IDs: {ticket_id}{suffix} (e.g. T4 -> T4a, T4b)
    - First sub-ticket inherits the original's blocked_by
    - Each subsequent sub-ticket blocked_by the previous one
    - Dependents of the original are rewired to the last sub-ticket
    - Sub-tickets inherit zone, checks from the original
    """
    if ticket_id in already_split:
        return tickets, f"ticket {ticket_id} was already split"
    if not sub_tickets:
        return tickets, "no sub-tickets provided"
    if len(sub_tickets) > MAX_SPLIT_SUBTICKETS:
        return tickets, f"too many sub-tickets: {len(sub_tickets)} > {MAX_SPLIT_SUBTICKETS}"

    original = next((t for t in tickets if t.id == ticket_id), None)
    if original is None:
        return tickets, f"ticket {ticket_id} not found"

    suffixes = [st.suffix for st in sub_tickets]
    if len(set(suffixes)) != len(suffixes):
        return tickets, f"duplicate suffixes: {suffixes}"
    for s in suffixes:
        if not s or not s.isalpha() or not s.islower() or len(s) != 1:
            return tickets, f"invalid suffix: {s!r} (must be single lowercase letter)"

    new_ids = [f"{ticket_id}{st.suffix}" for st in sub_tickets]
    existing_ids = {t.id for t in tickets}
    conflict = existing_ids & set(new_ids)
    if conflict:
        return tickets, f"sub-ticket IDs already exist: {sorted(conflict)}"

    last_id = new_ids[-1]
    result: list[Ticket] = []
    for t in tickets:
        if t.id == ticket_id:
            for i, st in enumerate(sub_tickets):
                sub_id = new_ids[i]
                if i == 0:
                    sub_blocked_by = original.blocked_by
                else:
                    sub_blocked_by = (new_ids[i - 1],)
                result.append(
                    Ticket(
                        id=sub_id,
                        title=f"{original.title} ({st.title})",
                        scope=st.scope or original.scope,
                        blocked_by=sub_blocked_by,
                        checks=original.checks,
                        done_when=st.done_when,
                        zone=original.zone,
                        requires_new_file=st.requires_new_file,
                    )
                )
        else:
            rewired = tuple(last_id if dep == ticket_id else dep for dep in t.blocked_by)
            if rewired != t.blocked_by:
                result.append(
                    Ticket(
                        id=t.id,
                        title=t.title,
                        scope=t.scope,
                        blocked_by=rewired,
                        checks=t.checks,
                        done_when=t.done_when,
                        zone=t.zone,
                        requires_new_file=t.requires_new_file,
                    )
                )
            else:
                result.append(t)

    return result, ""


def danger_rating(
    standards: ReviewAxisResult,
    spec: ReviewAxisResult,
    verify: VerifyResult,
) -> DangerRating:
    """Compute merge-danger rating from review axes and verify results.

    low:    no errors on either axis, verify green
    medium: warnings present, or verify had non-blocking issues
    high:   any error-severity finding, or verify failed
    """
    all_findings = list(standards.findings) + list(spec.findings)
    errors = [f for f in all_findings if f.severity == "error"]
    warnings = [f for f in all_findings if f.severity == "warning"]

    if errors:
        reasons = "; ".join(f"{f.file}:{f.line} {f.message}" for f in errors[:3])
        if len(errors) > 3:
            reasons += f"; and {len(errors) - 3} more"
        return DangerRating(level="high", reasons=reasons)

    if not verify.static_ok or verify.ci_state not in ("", "green"):
        reasons = "verify failed"
        if verify.static_log:
            reasons += f": {verify.static_log[:200]}"
        elif verify.ci_log:
            reasons += f": {verify.ci_log[:200]}"
        return DangerRating(level="high", reasons=reasons)

    if warnings:
        reasons = "; ".join(f"{f.file}:{f.line} {f.message}" for f in warnings[:3])
        if len(warnings) > 3:
            reasons += f"; and {len(warnings) - 3} more"
        return DangerRating(level="medium", reasons=reasons)

    return DangerRating(level="low", reasons="no errors or warnings; verify green")
