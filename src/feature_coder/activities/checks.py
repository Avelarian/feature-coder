"""Check activities: slice checks in a sandbox, protected-path check via GitHub."""

from __future__ import annotations

from datetime import timedelta

import mistralai.workflows as workflows

from ..models import ChecksResult


@workflows.activity(start_to_close_timeout=timedelta(hours=2))
async def slice_checks(branch: str) -> ChecksResult:
    from .. import gitio

    return gitio.run_slice_checks(branch)


@workflows.activity(start_to_close_timeout=timedelta(minutes=2))
async def protected_check(base: str, head: str) -> bool:
    from .. import gitio

    files = await gitio.changed_files(base, head)
    return gitio.protected_paths_untouched(files)
