from __future__ import annotations

import hashlib
import math
import re

from .models import SpecPrUpdate

_COST_ENTRY = re.compile(
    r"^<!-- feature-coder-cost-v1 ([0-9a-f]{64}) ([0-9]+(?:\.[0-9]+)?) -->$",
    re.MULTILINE,
)
_LEGACY_ENTRY = re.compile(
    r"^<!-- feature-coder-legacy-cost-v1 ([0-9]+(?:\.[0-9]+)?) -->$",
    re.MULTILINE,
)
_LEGACY_TOTAL = re.compile(r"^Total cost: EUR ([0-9]+(?:\.[0-9]+)?)$", re.MULTILINE)


def _legacy_cost(existing_body: str | None) -> float:
    if existing_body is None:
        return 0.0
    entry = _LEGACY_ENTRY.search(existing_body)
    if entry is not None:
        return float(entry.group(1))
    total = _LEGACY_TOTAL.search(existing_body)
    if total is not None:
        return float(total.group(1))
    return 0.0


def _cost_entries(existing_body: str | None) -> dict[str, float]:
    if existing_body is None:
        return {}
    return {match.group(1): float(match.group(2)) for match in _COST_ENTRY.finditer(existing_body)}


def render_pr_body(existing_body: str | None, update: SpecPrUpdate) -> str:
    if not update.execution_id:
        raise ValueError("execution_id is required for the PR cost ledger")
    if update.run_cost_eur < 0 or not math.isfinite(update.run_cost_eur):
        raise ValueError("run_cost_eur must be a finite non-negative number")

    legacy_cost = _legacy_cost(existing_body)
    entries = _cost_entries(existing_body)
    execution_key = hashlib.sha256(update.execution_id.encode()).hexdigest()
    entries[execution_key] = update.run_cost_eur
    total_cost = legacy_cost + sum(entries.values())

    lines = [
        "## Summary",
        f"- Spec `{update.spec_id}`, status: {update.status}",
        "",
        "## Tickets",
    ]
    lines.extend(f"- {ticket_id}: integrated" for ticket_id in update.integrated_ticket_ids)
    lines.extend(
        [
            "",
            "## Recorded cost",
            f"- Total recorded cost: EUR {total_cost:.4f}",
            f"- Pre-stability usage: unmetered (legacy recorded total EUR {legacy_cost:.4f}).",
            "",
            f"<!-- feature-coder-legacy-cost-v1 {legacy_cost:.10f} -->",
        ]
    )
    lines.extend(
        f"<!-- feature-coder-cost-v1 {key} {entries[key]:.10f} -->" for key in sorted(entries)
    )
    return "\n".join(lines)
