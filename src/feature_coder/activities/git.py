"""Git activities: branches, file writes, fast-forward, PR (idempotent)."""

from __future__ import annotations

from datetime import timedelta

import mistralai.workflows as workflows


@workflows.activity(start_to_close_timeout=timedelta(minutes=5))
async def ensure_branch_activity(base: str, branch: str) -> None:
    from .. import gitio

    await gitio.ensure_branch(base, branch)


@workflows.activity(start_to_close_timeout=timedelta(minutes=5))
async def fast_forward_activity(target_branch: str, source_branch: str) -> None:
    from .. import gitio

    await gitio.fast_forward(target_branch, source_branch)


@workflows.activity(start_to_close_timeout=timedelta(minutes=5))
async def write_file_activity(path: str, content: str, branch: str, message: str) -> str:
    from .. import gitio

    return await gitio.write_text(path, content, branch, message)


@workflows.activity(start_to_close_timeout=timedelta(minutes=5))
async def open_pr_activity(head: str, base: str, title: str, body: str) -> str:
    from .. import gitio

    return await gitio.open_pr(head, base, title, body)


@workflows.activity(start_to_close_timeout=timedelta(minutes=5))
async def ticket_integrated(spec_branch: str, spec_id: str, ticket_id: str) -> bool:
    from .. import gitio

    return await gitio.ticket_integrated(spec_branch, spec_id, ticket_id)
