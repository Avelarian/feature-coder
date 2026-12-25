"""Plain data models for the feature-coder chain. JSON-serializable only."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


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
    checks: tuple[str, ...] | None = None
    done_when: str = ""
    zone: str = ""
    requires_new_file: tuple[str, ...] = ()


@dataclass(frozen=True)
class FileChange:
    path: str
    content: str | None


@dataclass(frozen=True)
class AgentRunResult:
    changes: tuple[FileChange, ...]
    report: str
    questions: str
    cost_eur: float
    infrastructure_error: str = ""
    scope_drift: tuple[str, ...] = ()
    stop_reason: str = ""
    min_input_tokens: int = 0
    max_input_tokens: int = 0
    mean_input_tokens: int = 0
    total_tokens: int = 0
    llm_calls: int = 0


@dataclass
class UsageAccumulator:
    """Aggregate per-call input token stats across a ticket's agent runs."""

    min_input_tokens: int = 0
    max_input_tokens: int = 0
    total_tokens: int = 0
    llm_calls: int = 0
    context_resets: int = 0
    _mean_weighted_sum: int = 0

    def add(self, run: AgentRunResult) -> None:
        if run.llm_calls <= 0:
            return
        if self.llm_calls == 0 or run.min_input_tokens < self.min_input_tokens:
            self.min_input_tokens = run.min_input_tokens
        self.max_input_tokens = max(self.max_input_tokens, run.max_input_tokens)
        self._mean_weighted_sum += run.mean_input_tokens * run.llm_calls
        self.llm_calls += run.llm_calls
        self.total_tokens += run.total_tokens

    @property
    def mean_input_tokens(self) -> int:
        if self.llm_calls == 0:
            return 0
        return self._mean_weighted_sum // self.llm_calls

    def fields(self) -> dict[str, Any]:
        return {
            "min_input_tokens": self.min_input_tokens,
            "max_input_tokens": self.max_input_tokens,
            "mean_input_tokens": self.mean_input_tokens,
            "total_tokens": self.total_tokens,
            "llm_calls": self.llm_calls,
            "context_resets": self.context_resets,
        }


@dataclass(frozen=True)
class PreparedBranch:
    name: str
    attempt: int


def project_for_ticket(ticket: Ticket) -> str:
    if ticket.checks is not None and "frontend" in ticket.checks:
        return "frontend"
    return "backend"


@dataclass(frozen=True)
class IntegrationDiverged:
    target_sha: str
    source_sha: str
    message: str


@dataclass(frozen=True)
class CheckRun:
    name: str
    status: str
    conclusion: str = ""
    log: str = ""
    started_at: str = ""
    id: int = 0


@dataclass(frozen=True)
class CheckStatus:
    """Evaluated CI verdict. state: pending|green|red|missing|timeout."""

    state: str
    log: str = ""


@dataclass(frozen=True)
class TicketResult:
    ticket_id: str
    status: str  # "green" | "blocked" | "integration_diverged"
    attempts: int
    commit_sha: str
    report: str
    cost_eur: float
    scope_drift: tuple[str, ...] = ()
    required_files_missing: tuple[str, ...] = ()
    min_input_tokens: int = 0
    max_input_tokens: int = 0
    mean_input_tokens: int = 0
    total_tokens: int = 0
    llm_calls: int = 0
    context_resets: int = 0


@dataclass(frozen=True)
class SpecPrUpdate:
    spec_id: str
    status: str
    integrated_ticket_ids: tuple[str, ...]
    execution_id: str
    run_cost_eur: float
    create: bool


@dataclass
class SpecRunResult:
    spec_id: str
    status: str  # completed | paused_max_tickets | blocked | capped | integration_diverged
    # | verify_failed | awaiting_human_merge | calibrating | tickets_rejected | questions_raised
    pr_url: str = ""
    tickets: list[TicketResult] = field(default_factory=list)
    total_cost_eur: float = 0.0
    total_scope_drift_count: int = 0
    total_tokens: int = 0
    min_input_tokens: int = 0
    max_input_tokens: int = 0
    mean_input_tokens: int = 0
    total_llm_calls: int = 0
    context_resets: int = 0
    calibration_standards_json: str = ""
    calibration_spec_review_json: str = ""
    calibration_danger_rating_json: str = ""
    calibration_approver_json: str = ""


@dataclass(frozen=True)
class Finding:
    severity: str  # "info" | "warning" | "error"
    file: str
    line: int
    message: str


@dataclass(frozen=True)
class JudgeResult:
    coherent: bool
    findings: tuple[Finding, ...]
    feedback: str
    cost_eur: float = 0.0


@dataclass(frozen=True)
class DiffFileInfo:
    filename: str
    status: str  # "added" | "modified" | "removed"
    additions: int
    deletions: int
    patch: str


@dataclass(frozen=True)
class DiffStats:
    files: tuple[DiffFileInfo, ...]
    total_additions: int
    total_deletions: int


@dataclass(frozen=True)
class VerifyResult:
    static_ok: bool
    static_log: str
    ci_state: str
    ci_log: str


@dataclass(frozen=True)
class ReviewAxisResult:
    axis: str  # "standards" | "spec"
    findings: tuple[Finding, ...]
    summary: str
    cost_eur: float = 0.0


@dataclass(frozen=True)
class DangerRating:
    level: str  # "low" | "medium" | "high"
    reasons: str


@dataclass(frozen=True)
class ApproverResult:
    approved: bool
    merged: bool
    comments: str
    cost_eur: float = 0.0


@dataclass(frozen=True)
class TicketReviewResult:
    approved: bool
    feedback: str
    cost_eur: float = 0.0


@dataclass(frozen=True)
class SubTicket:
    suffix: str
    title: str
    scope: str
    done_when: str
    requires_new_file: tuple[str, ...] = ()


@dataclass(frozen=True)
class TicketSplitResult:
    should_split: bool
    reason: str
    sub_tickets: tuple[SubTicket, ...] = ()
    cost_eur: float = 0.0


@dataclass(frozen=True)
class PolicyViolation:
    check: str
    path: str
    message: str


@dataclass(frozen=True)
class DiffPolicyResult:
    ok: bool
    violations: tuple[PolicyViolation, ...]


@dataclass(frozen=True)
class HumanTriggerResult:
    triggered: bool
    triggers: tuple[str, ...]
