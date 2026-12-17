"""Check activities: slice checks in a sandbox, protected-path check via git."""

from __future__ import annotations

from datetime import timedelta

import mistralai.workflows as workflows
from mistralai.workflows import Depends
from mistralai.workflows.plugins.mistralai.connectors import ConnectorClient

from ..models import ChecksResult
from .slots import github_slot


@workflows.activity(start_to_close_timeout=timedelta(hours=2))
async def slice_checks(branch: str) -> ChecksResult:
    from .. import gitio

    return await gitio.run_slice_checks(branch)


@workflows.activity(start_to_close_timeout=timedelta(minutes=5))
async def protected_check(
    base: str,
    head: str,
    gh: ConnectorClient | None = Depends(github_slot),  # noqa: B008
) -> bool:
    from .. import gitio

    files = await gitio.changed_files(gh, base, head)
    return gitio.protected_paths_untouched(files)
