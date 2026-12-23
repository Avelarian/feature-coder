"""Verify phase activities: static checks on the spec branch diff."""

from __future__ import annotations

from datetime import timedelta

from .. import decisions
from ..models import VerifyResult
from .heartbeat import heartbeat_activity


@heartbeat_activity(start_to_close_timeout=timedelta(minutes=5))
async def verify_static(
    spec_branch: str,
    base_branch: str,
    max_lines: int = decisions.DEFAULT_MAX_DIFF_LINES,
    max_files: int = decisions.DEFAULT_MAX_DIFF_FILES,
    pr_number: int | None = None,
) -> VerifyResult:
    from .. import gitio

    if pr_number is not None:
        stats = await gitio.get_pr_diff_stats(pr_number)
    else:
        stats = await gitio.get_diff_stats(base_branch, spec_branch)
    static_ok, static_log = decisions.evaluate_static_checks(
        stats.files,
        max_lines=max_lines,
        max_files=max_files,
    )
    return VerifyResult(
        static_ok=static_ok,
        static_log=static_log,
        ci_state="",
        ci_log="",
    )
