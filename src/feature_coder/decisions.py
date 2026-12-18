"""Pure decision logic for the chain. No I/O, no SDK imports."""

from __future__ import annotations

from .models import Ticket

MAX_ATTEMPTS = 3
DEFAULT_CAP_EUR = 2.0
CI_POLL_SECONDS = 60
CI_TIMEOUT_MINUTES = 30


def check_outcome(state: str) -> str:
    """Map a CI check state to 'ok' | 'code_failure' | 'infra'."""
    if state == "green":
        return "ok"
    if state == "red":
        return "code_failure"
    return "infra"  # pending/missing/timeout: no verdict from CI = infra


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
