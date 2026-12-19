"""Check activities: CI check-runs polling and protected-path check via git."""

from __future__ import annotations

from datetime import timedelta

from ..models import CheckRun
from .heartbeat import heartbeat_activity


@heartbeat_activity(start_to_close_timeout=timedelta(minutes=5))
async def commit_sha(branch: str) -> str:
    from .. import gitio

    return await gitio.commit_sha(branch)


@heartbeat_activity(start_to_close_timeout=timedelta(minutes=5))
async def poll_checks(sha: str) -> list[CheckRun]:
    from .. import gitio

    return await gitio.check_runs(sha)


@heartbeat_activity(start_to_close_timeout=timedelta(minutes=5))
async def protected_check(base: str, head: str) -> bool:
    from .. import gitio

    files = await gitio.changed_files(base, head)
    return gitio.protected_paths_untouched(files)
