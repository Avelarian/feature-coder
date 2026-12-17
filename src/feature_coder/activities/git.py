"""Git activities: branches, file writes, fast-forward, PR (idempotent)."""

from __future__ import annotations

from datetime import timedelta

import mistralai.workflows as workflows
from mistralai.workflows import Depends
from mistralai.workflows.plugins.mistralai.connectors import ConnectorClient

from .slots import github_slot


@workflows.activity(start_to_close_timeout=timedelta(minutes=5))
async def ensure_branch_activity(
    base: str,
    branch: str,
    gh: ConnectorClient | None = Depends(github_slot),  # noqa: B008
) -> None:
    from .. import gitio

    await gitio.ensure_branch(gh, base, branch)


@workflows.activity(start_to_close_timeout=timedelta(minutes=5))
async def fast_forward_activity(
    target_branch: str,
    source_branch: str,
    gh: ConnectorClient | None = Depends(github_slot),  # noqa: B008
) -> None:
    from .. import gitio

    await gitio.fast_forward(gh, target_branch, source_branch)


@workflows.activity(start_to_close_timeout=timedelta(minutes=5))
async def write_file_activity(
    path: str,
    content: str,
    branch: str,
    message: str,
    gh: ConnectorClient | None = Depends(github_slot),  # noqa: B008
) -> str:
    from .. import gitio

    return await gitio.write_text(gh, path, content, branch, message)


@workflows.activity(start_to_close_timeout=timedelta(minutes=5))
async def open_pr_activity(
    head: str,
    base: str,
    title: str,
    body: str,
    gh: ConnectorClient | None = Depends(github_slot),  # noqa: B008
) -> str:
    from .. import gitio

    return await gitio.open_pr(gh, head, base, title, body)
