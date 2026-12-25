"""Git activities: branches, file writes, fast-forward, PR (idempotent)."""

from __future__ import annotations

from datetime import timedelta

from ..errors import GitHubHardError
from ..models import FileChange, IntegrationDiverged, PreparedBranch, SpecPrUpdate
from .heartbeat import heartbeat_activity


@heartbeat_activity(start_to_close_timeout=timedelta(minutes=5))
async def check_github_token_activity() -> None:
    from .. import gitio

    await gitio.check_github_token()


@heartbeat_activity(start_to_close_timeout=timedelta(minutes=5))
async def load_repo_config_activity(branch: str) -> str:
    """Load .feature-coder.yml from the target repo. Returns raw YAML text or empty."""
    from .. import gitio

    try:
        return await gitio.read_text(".feature-coder.yml", branch)
    except Exception:
        return ""


@heartbeat_activity(start_to_close_timeout=timedelta(minutes=5))
async def read_text_activity(path: str, branch: str) -> str:
    """Read a repo file; returns "" when the file does not exist on the branch."""
    from .. import gitio

    return await gitio.read_text_or_empty(path, branch)


@heartbeat_activity(start_to_close_timeout=timedelta(minutes=5))
async def sync_branch_activity(branch: str, base_branch: str) -> str:
    """Merge base_branch into branch on GitHub. Returns merged|up-to-date|conflict|missing."""
    from .. import gitio

    return await gitio.sync_branch(branch, base_branch)


@heartbeat_activity(start_to_close_timeout=timedelta(minutes=5))
async def get_pr_head_branch_activity(pr_number: int) -> str:
    from .. import gitio

    return await gitio.get_pr_head_branch(pr_number)


@heartbeat_activity(start_to_close_timeout=timedelta(minutes=5))
async def get_pr_base_branch_activity(pr_number: int) -> str:
    from .. import gitio

    return await gitio.get_pr_base_branch(pr_number)


@heartbeat_activity(start_to_close_timeout=timedelta(minutes=5))
async def ensure_branch_activity(base: str, branch: str) -> PreparedBranch:
    from .. import gitio

    return await gitio.ensure_branch(base, branch)


@heartbeat_activity(start_to_close_timeout=timedelta(minutes=5))
async def write_file_changes_activity(
    branch: str,
    changes: list[FileChange],
    scope: str,
    idempotency_key: str,
    message: str,
    ticket_trailer: str = "",
    zone_patterns: tuple[str, ...] = (),
    deny_patterns: tuple[str, ...] = (),
) -> str:
    from .. import gitio

    return await gitio.write_file_changes(
        branch,
        changes,
        scope=scope,
        idempotency_key=idempotency_key,
        message=message,
        ticket_trailer=ticket_trailer,
        zone_patterns=zone_patterns,
        deny_patterns=deny_patterns,
    )


@heartbeat_activity(start_to_close_timeout=timedelta(minutes=5))
async def fast_forward_activity(
    target_branch: str,
    source_branch: str,
    expected_sha: str | None = None,
) -> IntegrationDiverged | None:
    from .. import gitio

    try:
        await gitio.fast_forward(target_branch, source_branch, expected_sha)
    except GitHubHardError as error:
        normalized = str(error).lower().replace("-", " ")
        if error.status_code != 422 or "fast forward" not in normalized:
            raise
        target_sha = await gitio.commit_sha(target_branch)
        source_sha = await gitio.commit_sha(source_branch)
        return IntegrationDiverged(
            target_sha=target_sha,
            source_sha=source_sha,
            message=str(error),
        )
    return None


@heartbeat_activity(start_to_close_timeout=timedelta(minutes=5))
async def write_file_activity(path: str, content: str, branch: str, message: str) -> str:
    from .. import gitio

    return await gitio.write_text(path, content, branch, message)


@heartbeat_activity(start_to_close_timeout=timedelta(minutes=5))
async def open_pr_activity(head: str, base: str, title: str, update: SpecPrUpdate) -> str:
    from .. import gitio

    return await gitio.open_pr(head, base, title, update)


@heartbeat_activity(start_to_close_timeout=timedelta(minutes=5))
async def ticket_integrated(spec_branch: str, spec_id: str, ticket_id: str) -> bool:
    from .. import gitio

    return await gitio.ticket_integrated(spec_branch, spec_id, ticket_id)
