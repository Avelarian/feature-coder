"""Pure decision logic for the chain. No I/O, no SDK imports."""

from __future__ import annotations

from collections.abc import Sequence

from .constants import MAX_ATTEMPTS as MAX_ATTEMPTS
from .models import CheckRun, CheckStatus, Ticket

DEFAULT_CAP_EUR = 2.0
CI_POLL_SECONDS = 60
CI_TIMEOUT_SECONDS = 30 * 60
MAX_CONSECUTIVE_INFRA_FAILURES = 5
INFRA_BACKOFF_BASE_SECONDS = 5
INFRA_BACKOFF_CAP_SECONDS = 60
TICKET_TIMEOUT_MINUTES = 60
HEARTBEAT_INTERVAL_SECONDS: float = 30.0
HEARTBEAT_TIMEOUT_SECONDS: float = 90.0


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
