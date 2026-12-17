"""Spec activities: load the spec, draft tickets, persist them to the spec branch."""

from __future__ import annotations

import re
from datetime import timedelta

import mistralai.workflows as workflows
from mistralai.workflows import Depends
from mistralai.workflows.plugins.mistralai.connectors import ConnectorClient

from .. import parsing
from ..constants import BASE_BRANCH
from ..models import Spec, Ticket
from .slots import github_slot


@workflows.activity(start_to_close_timeout=timedelta(minutes=2))
async def load_spec(
    spec_id: str,
    gh: ConnectorClient | None = Depends(github_slot),  # noqa: B008
) -> Spec:
    from .. import gitio

    return parsing.parse_spec(await gitio.read_text(gh, f"specs/{spec_id}/spec.md", BASE_BRANCH))


def _suggested_breakdown(body: str) -> list[Ticket]:
    match = re.search(
        r"^#+\s*Suggested ticket breakdown.*$\n(.*?)(?=^#+\s|\Z)", body, re.MULTILINE | re.DOTALL
    )
    if not match:
        raise ValueError("spec has no 'Suggested ticket breakdown' section")
    items = re.findall(r"^\s*\d+\.\s+(.+?)\s*$", match.group(1), re.MULTILINE)
    if not items:
        raise ValueError("suggested ticket breakdown is empty")
    tickets: list[Ticket] = []
    for index, item in enumerate(items):
        tid = f"T{index + 1}"
        title = item.split("(")[0].strip().rstrip("+").strip()
        blocked = (tickets[-1].id,) if tickets else ()
        tickets.append(Ticket(id=tid, title=title or item, scope=item, blocked_by=blocked))
    return tickets


@workflows.activity(start_to_close_timeout=timedelta(minutes=2))
async def draft_tickets(spec: Spec) -> str:
    tickets = _suggested_breakdown(spec.body)
    return parsing.render_tickets_md(spec.spec_id, tickets)


@workflows.activity(start_to_close_timeout=timedelta(minutes=2))
async def read_tickets(
    spec_id: str,
    branch: str,
    gh: ConnectorClient | None = Depends(github_slot),  # noqa: B008
) -> str:
    from .. import gitio

    return await gitio.read_text(gh, f"specs/{spec_id}/tickets.md", branch)


@workflows.activity(start_to_close_timeout=timedelta(minutes=5))
async def write_spec_file(
    spec_id: str,
    branch: str,
    filename: str,
    content: str,
    gh: ConnectorClient | None = Depends(github_slot),  # noqa: B008,
) -> str:
    from .. import gitio

    return await gitio.write_text(
        gh, f"specs/{spec_id}/{filename}", content, branch, f"chore(spec {spec_id}): {filename}"
    )
