"""Plain data models for the feature-coder chain. JSON-serializable only."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Spec:
    spec_id: str
    title: str
    status: str
    body: str


@dataclass(frozen=True)
class Ticket:
    id: str
    title: str
    scope: str
    blocked_by: tuple[str, ...] = ()


@dataclass(frozen=True)
class AgentRunResult:
    commit_sha: str
    report: str
    questions: str
    cost_eur: float


@dataclass(frozen=True)
class CheckStatus:
    """CI check-runs verdict for a commit SHA. state: pending|green|red|missing."""

    state: str
    log: str = ""


@dataclass(frozen=True)
class TicketResult:
    ticket_id: str
    status: str  # "green" | "blocked"
    attempts: int
    commit_sha: str
    report: str
    cost_eur: float


@dataclass
class SpecRunResult:
    spec_id: str
    status: str  # "completed" | "blocked" | "capped"
    pr_url: str = ""
    tickets: list[TicketResult] = field(default_factory=list)
    total_cost_eur: float = 0.0
