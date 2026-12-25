"""GitHub REST I/O and coding-agent sandbox runs.

Worker reads, writes, branch operations, and PR management use GitHub REST with
`GITHUB_TOKEN`. The coding sandbox uses a public clone URL without push
credentials; the agent returns file changes for the worker to validate and write.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import logging
import os
import uuid
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel

from .constants import BASE_BRANCH, MAX_ATTEMPTS, PROTECTED_PATHS, TARGET_REPO
from .costing import UsageReporter
from .errors import (
    GitHubHardError,
    GitHubInfraError,
    GitHubVerificationError,
    InfraError,
    MissingGitHubTokenError,
)
from .file_changes import validate_file_changes
from .models import (
    AgentRunResult,
    ApproverResult,
    CheckRun,
    DiffFileInfo,
    DiffStats,
    FileChange,
    Finding,
    JudgeResult,
    PreparedBranch,
    ReviewAxisResult,
    Spec,
    SpecPrUpdate,
    SubTicket,
    Ticket,
    TicketReviewResult,
    TicketSplitResult,
)
from .pr_body import render_pr_body

if TYPE_CHECKING:
    from .agent_hooks import SessionTracker

logger = logging.getLogger(__name__)

GITHUB_API = "https://api.github.com"


def _env_token() -> str:
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        raise MissingGitHubTokenError()
    return token


@contextlib.contextmanager
def _agent_model_key() -> Any:
    """Point mistralai-agents at AGENT_API_KEY (model access) when bound."""
    override = os.environ.get("AGENT_API_KEY")
    if not override:
        yield
        return
    old = os.environ.get("MISTRAL_API_KEY")
    os.environ["MISTRAL_API_KEY"] = override
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("MISTRAL_API_KEY", None)
        else:
            os.environ["MISTRAL_API_KEY"] = old


def _idempotency_nonce() -> str:
    """Unique per activity invocation, so each agent run gets a fresh SDK session.

    The Mistral Agents SDK caches local sessions in-memory by idempotency_key
    (runtime.start_once). A deterministic key returns a previously closed session
    on retry, raising LocalSessionClosedError. A random nonce per invocation
    ensures every agent run starts a fresh session.
    """
    return uuid.uuid4().hex[:12]


async def _rest(method: str, path: str, **kwargs: Any) -> httpx.Response:
    token = _env_token()
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    try:
        async with httpx.AsyncClient(base_url=GITHUB_API, headers=headers, timeout=60) as client:
            response = await client.request(method, path, **kwargs)
    except httpx.TimeoutException as error:
        raise GitHubInfraError(
            f"infra: GitHub {method} {path} timed out: {error}",
            status_code=None,
            body_excerpt="",
        ) from error

    excerpt = " ".join(response.text.split())[:300]
    message = f"GitHub {method} {path} failed with {response.status_code}: {excerpt}"
    if 500 <= response.status_code <= 599:
        raise GitHubInfraError(
            f"infra: {message}",
            status_code=response.status_code,
            body_excerpt=excerpt,
        )
    if response.status_code >= 400:
        raise GitHubHardError(
            message,
            status_code=response.status_code,
            body_excerpt=excerpt,
        )
    return response


def _repo_url() -> str:
    return f"https://github.com/{TARGET_REPO}.git"


async def check_github_token() -> None:
    """Fail before model execution when the worker token is missing or rejected."""
    _env_token()
    try:
        await _rest("GET", f"/repos/{TARGET_REPO}")
    except GitHubHardError as error:
        if error.status_code != 401:
            raise
        raise GitHubHardError(
            "GITHUB_TOKEN expired, revoked, or invalid",
            status_code=401,
            body_excerpt=error.body_excerpt,
        ) from error


def _ref_sha(response: httpx.Response) -> str:
    payload: Any = response.json()
    sha = payload.get("object", {}).get("sha")
    if not isinstance(sha, str) or not sha:
        raise GitHubVerificationError("GitHub ref response is missing object.sha")
    return sha


def _object_sha(response: httpx.Response, description: str) -> str:
    payload: Any = response.json()
    sha = payload.get("sha")
    if not isinstance(sha, str) or not sha:
        raise GitHubVerificationError(f"GitHub {description} response is missing sha")
    return sha


def _commit_tree_sha(response: httpx.Response) -> str:
    payload: Any = response.json()
    tree = payload.get("tree")
    sha = tree.get("sha") if isinstance(tree, dict) else None
    if not isinstance(sha, str) or not sha:
        raise GitHubVerificationError("GitHub commit response is missing tree.sha")
    return sha


def _commit_message(response: httpx.Response) -> str:
    payload: Any = response.json()
    message = payload.get("message")
    if not isinstance(message, str):
        raise GitHubVerificationError("GitHub commit response is missing message")
    return message


def _tree_entries(response: httpx.Response) -> dict[str, dict[str, Any]]:
    payload: Any = response.json()
    if payload.get("truncated") is True:
        raise GitHubVerificationError("GitHub base tree is truncated")
    raw_entries = payload.get("tree", [])
    if not isinstance(raw_entries, list):
        raise GitHubVerificationError("GitHub tree response is missing tree entries")
    entries: dict[str, dict[str, Any]] = {}
    for raw in raw_entries:
        if not isinstance(raw, dict) or not isinstance(raw.get("path"), str):
            raise GitHubVerificationError("GitHub tree response has an invalid entry")
        item = cast(dict[str, Any], raw)
        entries[cast(str, item["path"])] = item
    return entries


def _pr_url(response: httpx.Response) -> str:
    payload: Any = response.json()
    value = payload.get("html_url")
    if not isinstance(value, str):
        raise GitHubVerificationError("GitHub PR response is missing html_url")
    parsed = urlparse(value)
    parts = parsed.path.strip("/").split("/")
    if (
        parsed.scheme != "https"
        or parsed.netloc != "github.com"
        or len(parts) != 4
        or parts[2] != "pull"
        or not parts[3].isdigit()
    ):
        raise GitHubVerificationError(f"invalid GitHub PR URL: {value!r}")
    return value


async def read_text(path: str, branch: str = BASE_BRANCH) -> str:
    """Read a repo file through the Contents API."""
    response = await _rest(
        "GET",
        f"/repos/{TARGET_REPO}/contents/{path}",
        params={"ref": branch},
    )
    data = response.json()
    if data.get("encoding") == "base64":
        return str(base64.b64decode(data["content"]).decode("utf-8"))
    return str(data.get("content", ""))


async def read_text_or_empty(path: str, branch: str = BASE_BRANCH) -> str:
    """Read a repo file, returning "" when it does not exist on the branch."""
    try:
        return await read_text(path, branch)
    except GitHubHardError as error:
        if error.status_code == 404:
            return ""
        raise


async def sync_branch(base: str, head: str) -> str:
    """Merge head into base via the GitHub merges API.

    Returns 'merged', 'up-to-date', 'conflict', or 'missing' (base absent).
    Used to keep long-lived spec branches in sync with the default branch so
    the final spec PR does not conflict.
    """
    try:
        response = await _rest(
            "POST",
            f"/repos/{TARGET_REPO}/merges",
            json={
                "base": base,
                "head": head,
                "commit_message": f"chore: sync {base} with {head}",
            },
        )
    except GitHubHardError as error:
        if error.status_code == 409:
            return "conflict"
        if error.status_code == 404:
            return "missing"
        raise
    if response.status_code == 204:
        return "up-to-date"
    return "merged"


MAX_TREE_ENTRIES = 200


async def list_repo_files(branch: str, max_entries: int = MAX_TREE_ENTRIES) -> str:
    """List tracked files on a branch as a compact newline-separated map.

    Uses the Git Trees API (recursive). Truncates to max_entries with a
    marker so the result stays small enough for an agent prompt.
    """
    ref = await _rest("GET", f"/repos/{TARGET_REPO}/git/ref/heads/{branch}")
    head_sha = _ref_sha(ref)
    commit = await _rest("GET", f"/repos/{TARGET_REPO}/git/commits/{head_sha}")
    tree_sha = _commit_tree_sha(commit)
    tree = await _rest(
        "GET",
        f"/repos/{TARGET_REPO}/git/trees/{tree_sha}",
        params={"recursive": "1"},
    )
    entries = _tree_entries(tree)
    paths = sorted(path for path, entry in entries.items() if entry.get("type") == "blob")
    if len(paths) > max_entries:
        shown = paths[:max_entries]
        return "\n".join(shown) + f"\n... {len(paths) - max_entries} more files"
    return "\n".join(paths)


async def write_text(path: str, content: str, branch: str, message: str) -> str:
    """Create/update a file and verify the branch head afterwards."""
    full = f"/repos/{TARGET_REPO}/contents/{path}"
    existing: httpx.Response | None
    try:
        existing = await _rest("GET", full, params={"ref": branch})
    except GitHubHardError as error:
        if error.status_code != 404:
            raise
        existing = None

    payload: dict[str, Any] = {
        "message": message,
        "content": base64.b64encode(content.encode()).decode(),
        "branch": branch,
    }
    if existing is not None:
        data = existing.json()
        current = str(base64.b64decode(data["content"]).decode("utf-8"))
        if current == content:
            return str(data["sha"])
        payload["sha"] = str(data["sha"])

    data = await _rest("PUT", full, json=payload)
    commit_sha = str(data.json()["commit"]["sha"])
    head = await _rest("GET", f"/repos/{TARGET_REPO}/git/ref/heads/{branch}")
    actual_sha = _ref_sha(head)
    if actual_sha != commit_sha:
        raise GitHubVerificationError(
            f"write head mismatch for {branch}: expected {commit_sha}, got {actual_sha}"
        )
    return commit_sha


async def write_file_changes(
    branch: str,
    changes: Sequence[FileChange],
    *,
    scope: str,
    idempotency_key: str,
    message: str,
    ticket_trailer: str = "",
    zone_patterns: tuple[str, ...] = (),
    deny_patterns: tuple[str, ...] = (),
) -> str:
    """Validate and atomically commit file changes through the Git Data API."""
    result = validate_file_changes(
        changes,
        scope,
        zone_patterns=zone_patterns,
        deny_patterns=deny_patterns if deny_patterns else PROTECTED_PATHS,
    )
    validated = result.changes
    if result.scope_drift:
        import logging

        logging.getLogger("feature_coder.audit").info(
            "scope_drift branch=%s files=%s", branch, list(result.scope_drift)
        )
    if not idempotency_key.strip():
        raise ValueError("idempotency_key must not be empty")

    ref = await _rest("GET", f"/repos/{TARGET_REPO}/git/ref/heads/{branch}")
    head_sha = _ref_sha(ref)
    if not validated:
        return head_sha

    commit = await _rest("GET", f"/repos/{TARGET_REPO}/git/commits/{head_sha}")
    base_tree_sha = _commit_tree_sha(commit)
    tree = await _rest(
        "GET",
        f"/repos/{TARGET_REPO}/git/trees/{base_tree_sha}",
        params={"recursive": "1"},
    )
    base_entries = _tree_entries(tree)
    tree_entries: list[dict[str, Any]] = []

    for change in validated:
        existing = base_entries.get(change.path)
        if existing is not None and existing.get("type") != "blob":
            raise GitHubVerificationError(f"{change.path}: base entry is not a blob")
        if change.content is None:
            if existing is None:
                continue
            tree_entries.append(
                {
                    "path": change.path,
                    "mode": str(existing.get("mode") or "100644"),
                    "type": "blob",
                    "sha": None,
                }
            )
            continue

        blob = await _rest(
            "POST",
            f"/repos/{TARGET_REPO}/git/blobs",
            json={"content": change.content, "encoding": "utf-8"},
        )
        blob_sha = _object_sha(blob, "blob")
        if existing is not None and existing.get("sha") == blob_sha:
            continue
        mode = str(existing.get("mode") or "100644") if existing is not None else "100644"
        tree_entries.append(
            {
                "path": change.path,
                "mode": mode,
                "type": "blob",
                "sha": blob_sha,
            }
        )

    if not tree_entries:
        return head_sha

    new_tree = await _rest(
        "POST",
        f"/repos/{TARGET_REPO}/git/trees",
        json={"base_tree": base_tree_sha, "tree": tree_entries},
    )
    new_tree_sha = _object_sha(new_tree, "tree")
    if new_tree_sha == base_tree_sha:
        return head_sha

    key_line = f"Idempotency-Key: {idempotency_key}"
    if key_line in _commit_message(commit).splitlines():
        raise GitHubVerificationError(
            f"idempotency key {idempotency_key} was already used with different changes"
        )

    commit_message = f"{message}\n\nIdempotency-Key: {idempotency_key}"
    if ticket_trailer:
        commit_message += f"\n{ticket_trailer}"

    new_commit = await _rest(
        "POST",
        f"/repos/{TARGET_REPO}/git/commits",
        json={
            "message": commit_message,
            "tree": new_tree_sha,
            "parents": [head_sha],
        },
    )
    new_commit_sha = _object_sha(new_commit, "commit")
    await _rest(
        "PATCH",
        f"/repos/{TARGET_REPO}/git/refs/heads/{branch}",
        json={"sha": new_commit_sha, "force": False},
    )

    actual_ref = await _rest("GET", f"/repos/{TARGET_REPO}/git/ref/heads/{branch}")
    actual_sha = _ref_sha(actual_ref)
    if actual_sha != new_commit_sha:
        raise GitHubVerificationError(
            f"write head mismatch for {branch}: expected {new_commit_sha}, got {actual_sha}"
        )
    verified_commit = await _rest("GET", f"/repos/{TARGET_REPO}/git/commits/{actual_sha}")
    if _commit_tree_sha(verified_commit) != new_tree_sha:
        raise GitHubVerificationError(f"commit tree mismatch for {actual_sha}")
    return actual_sha


def _branch_attempt(branch: str) -> int:
    prefix, separator, raw_attempt = branch.rpartition("-a")
    if not separator or not prefix or not raw_attempt.isdigit():
        return 0
    return int(raw_attempt)


async def ensure_branch(base: str, branch: str) -> PreparedBranch:
    """Prepare an attempt from the current base head without rewriting old work.

    An over-cap attempt is returned as a proposal without creating its branch.
    """
    attempt = _branch_attempt(branch)
    if branch == base:
        return PreparedBranch(name=branch, attempt=attempt)

    existing: httpx.Response | None
    try:
        existing = await _rest("GET", f"/repos/{TARGET_REPO}/branches/{branch}")
    except GitHubHardError as error:
        if error.status_code != 404:
            raise
        existing = None

    if existing is not None and branch.startswith("ticket/") and attempt > 0:
        response = await _rest(
            "GET",
            f"/repos/{TARGET_REPO}/compare/{base}...{branch}",
        )
        comparison = response.json()
        status = comparison.get("status")
        if status in ("identical", "ahead"):
            return PreparedBranch(name=branch, attempt=attempt)
        if status == "behind" and comparison.get("ahead_by") == 0:
            await fast_forward(branch, base)
            return PreparedBranch(name=branch, attempt=attempt)
        if status != "diverged":
            raise GitHubVerificationError(
                f"cannot prepare {branch} from {base}: comparison status {status!r}"
            )

        prefix = f"{branch.rsplit('-a', 1)[0]}-a"
        branches = await _rest(
            "GET",
            f"/repos/{TARGET_REPO}/branches",
            params={"per_page": 100},
        )
        attempts = [
            _branch_attempt(str(item.get("name", "")))
            for item in branches.json()
            if str(item.get("name", "")).startswith(prefix)
        ]
        attempt = max([attempt, *attempts]) + 1
        branch = f"{prefix}{attempt}"
        if attempt > MAX_ATTEMPTS:
            return PreparedBranch(name=branch, attempt=attempt)
    elif existing is not None:
        return PreparedBranch(name=branch, attempt=attempt)

    base_ref = await _rest("GET", f"/repos/{TARGET_REPO}/git/ref/heads/{base}")
    expected_sha = _ref_sha(base_ref)
    await _rest(
        "POST",
        f"/repos/{TARGET_REPO}/git/refs",
        json={"ref": f"refs/heads/{branch}", "sha": expected_sha},
    )
    created = await _rest("GET", f"/repos/{TARGET_REPO}/git/ref/heads/{branch}")
    actual_sha = _ref_sha(created)
    if actual_sha != expected_sha:
        raise GitHubVerificationError(
            f"branch {branch} points to {actual_sha}, expected {expected_sha}"
        )
    return PreparedBranch(name=branch, attempt=attempt)


async def fast_forward(
    target_branch: str,
    source_branch: str,
    expected_sha: str | None = None,
) -> None:
    """Point target_branch at the verified source head and verify the result."""
    source = await _rest("GET", f"/repos/{TARGET_REPO}/git/ref/heads/{source_branch}")
    source_sha = _ref_sha(source)
    if expected_sha is not None and source_sha != expected_sha:
        raise GitHubVerificationError(
            f"fast-forward source {source_branch} points to {source_sha}, expected {expected_sha}"
        )
    expected_sha = source_sha
    await _rest(
        "PATCH",
        f"/repos/{TARGET_REPO}/git/refs/heads/{target_branch}",
        json={"sha": expected_sha, "force": False},
    )
    target = await _rest("GET", f"/repos/{TARGET_REPO}/git/ref/heads/{target_branch}")
    actual_sha = _ref_sha(target)
    if actual_sha != expected_sha:
        raise GitHubVerificationError(
            f"fast-forward {target_branch} points to {actual_sha}, expected {expected_sha}"
        )


async def changed_files(base: str, head: str) -> list[str]:
    response = await _rest("GET", f"/repos/{TARGET_REPO}/compare/{base}...{head}")
    return [str(file["filename"]) for file in response.json().get("files", [])]


async def commit_sha(branch: str) -> str:
    """Head SHA of a branch through the Git Ref API."""
    response = await _rest("GET", f"/repos/{TARGET_REPO}/git/ref/heads/{branch}")
    return _ref_sha(response)


def _check_run(raw: dict[str, Any]) -> CheckRun:
    output = raw.get("output") or {}
    return CheckRun(
        id=int(raw.get("id") or 0),
        name=str(raw.get("name") or ""),
        status=str(raw.get("status") or ""),
        conclusion=str(raw.get("conclusion") or ""),
        log=str(output.get("summary") or ""),
        started_at=str(raw.get("started_at") or ""),
    )


async def check_runs(sha: str) -> list[CheckRun]:
    response = await _rest(
        "GET",
        f"/repos/{TARGET_REPO}/commits/{sha}/check-runs",
        params={"per_page": 100},
        headers={"Accept": "application/vnd.github+json"},
    )
    return [_check_run(raw) for raw in response.json().get("check_runs", [])]


async def ticket_integrated(spec_branch: str, spec_id: str, ticket_id: str) -> bool:
    """Return whether a commit with the ticket trailer is reachable from spec_branch.

    The worker adds a 'Feature-Coder-Ticket: <spec_id>-<ticket_id>' trailer to every
    commit it writes. A ticket is done only if such a commit exists in the spec
    branch's history. This is immune to stale branches pointing at the same commit
    as the spec branch (the old compare-based check false-positived on those).
    """
    trailer = f"Feature-Coder-Ticket: {spec_id}-{ticket_id}"
    response = await _rest(
        "GET",
        f"/repos/{TARGET_REPO}/commits",
        params={"sha": spec_branch, "per_page": 100},
    )
    commits = response.json()
    if not isinstance(commits, list):
        return False
    for commit in commits:
        message = commit.get("commit", {}).get("message", "")
        for line in message.splitlines():
            if line.strip() == trailer:
                return True
    return False


def protected_paths_untouched(files: list[str]) -> bool:
    return not any(f == p or f.startswith(p) for f in files for p in PROTECTED_PATHS)


async def open_pr(head: str, base: str, title: str, update: SpecPrUpdate) -> str:
    """Create or update a PR and return its validated URL."""
    owner = TARGET_REPO.split("/", 1)[0]
    existing = await _rest(
        "GET",
        f"/repos/{TARGET_REPO}/pulls",
        params={"state": "open", "head": f"{owner}:{head}"},
    )
    pulls = existing.json()
    if not pulls and not update.create:
        return ""
    raw_body = pulls[0].get("body") if pulls else None
    existing_body = raw_body if isinstance(raw_body, str) else None
    body = render_pr_body(existing_body, update)
    if pulls:
        number = int(pulls[0]["number"])
        response = await _rest(
            "PATCH",
            f"/repos/{TARGET_REPO}/pulls/{number}",
            json={"title": title, "body": body},
        )
    else:
        response = await _rest(
            "POST",
            f"/repos/{TARGET_REPO}/pulls",
            json={"title": title, "body": body, "head": head, "base": base},
        )
    return _pr_url(response)


_AGENT_INFRA_ERROR_CODES = frozenset(
    {
        "capability_execution_failed",
        "capability_unavailable",
        "sandbox_helper_failed",
        "sandbox_lost",
        "session_failed",
        "tool_execution_interrupted",
        "tool_execution_unavailable",
        "tool_timeout",
    }
)


class CoderOutput(BaseModel):
    report: str
    questions: str = ""
    infrastructure_error: str = ""


class JudgeFinding(BaseModel):
    severity: str
    file: str
    line: int
    message: str


class JudgeOutput(BaseModel):
    coherent: bool
    findings: list[JudgeFinding]
    feedback: str


class ReviewOutput(BaseModel):
    findings: list[JudgeFinding]
    summary: str


class ApproverOutput(BaseModel):
    approved: bool
    comments: str


class TicketReviewOutput(BaseModel):
    approved: bool
    feedback: str


class SubTicketOutput(BaseModel):
    suffix: str
    title: str
    scope: str
    done_when: str
    requires_new_file: list[str] = []


class TicketSplitOutput(BaseModel):
    should_split: bool
    reason: str
    sub_tickets: list[SubTicketOutput] = []


async def get_diff(base: str, head: str) -> str:
    """Unified diff text between two branches via the GitHub compare API."""
    response = await _rest(
        "GET",
        f"/repos/{TARGET_REPO}/compare/{base}...{head}",
        headers={"Accept": "application/vnd.github.diff"},
    )
    return response.text


async def get_pr_diff(pr_number: int) -> str:
    """Unified diff of a PR via the GitHub pulls API.

    Works for both open and merged PRs — unlike branch comparison,
    which returns empty for merged PRs where head and base point
    to the same commit.
    """
    response = await _rest(
        "GET",
        f"/repos/{TARGET_REPO}/pulls/{pr_number}",
        headers={"Accept": "application/vnd.github.diff"},
    )
    return response.text


async def get_pr_diff_stats(pr_number: int) -> DiffStats:
    """Per-file diff stats of a PR via the GitHub pulls files API."""
    response = await _rest(
        "GET",
        f"/repos/{TARGET_REPO}/pulls/{pr_number}/files",
        params={"per_page": 100},
    )
    raw_files = response.json()
    files = tuple(
        DiffFileInfo(
            filename=str(f.get("filename", "")),
            status=str(f.get("status", "modified")),
            additions=int(f.get("additions", 0)),
            deletions=int(f.get("deletions", 0)),
            patch=str(f.get("patch", "") or ""),
        )
        for f in raw_files
    )
    return DiffStats(
        files=files,
        total_additions=sum(f.additions for f in files),
        total_deletions=sum(f.deletions for f in files),
    )


async def get_diff_stats(base: str, head: str) -> DiffStats:
    """Per-file diff stats between two branches via the GitHub compare API."""
    response = await _rest("GET", f"/repos/{TARGET_REPO}/compare/{base}...{head}")
    raw_files = response.json().get("files", [])
    files = tuple(
        DiffFileInfo(
            filename=str(f.get("filename", "")),
            status=str(f.get("status", "modified")),
            additions=int(f.get("additions", 0)),
            deletions=int(f.get("deletions", 0)),
            patch=str(f.get("patch", "") or ""),
        )
        for f in raw_files
    )
    return DiffStats(
        files=files,
        total_additions=sum(f.additions for f in files),
        total_deletions=sum(f.deletions for f in files),
    )


async def _final_session_status(session_id: str) -> str:
    from mistralai import agents

    async for info in agents.list_sessions(host="local"):
        if info.id == session_id:
            if info.termination is None:
                return str(info.status)
            return f"{info.status} {type(info.termination).__name__}"
    return "unknown"


async def _cancel_agent_session(
    agent: Any,
    tracker: SessionTracker,
    result: Any,
) -> None:
    result_session_id = getattr(result, "session_id", None)
    session_id = tracker.session_id or result_session_id
    if not isinstance(session_id, str) or not session_id:
        return
    try:
        await agent.session(session_id).cancel()
        status = await _final_session_status(session_id)
    except Exception as error:
        logger.warning(
            "agent session cleanup failed session_id=%s status=unknown error_type=%s",
            session_id,
            type(error).__name__,
        )
        return
    logger.info("agent session cleanup session_id=%s status=%s", session_id, status)


async def run_agent_in_sandbox(
    spec: Spec,
    ticket: Ticket,
    branch: str,
    attempt: int,
    fix_report: str,
    idempotency_generation: int = 0,
    *,
    usage_reporter: UsageReporter | None = None,
    zone_patterns: tuple[str, ...] = (),
    deny_patterns: tuple[str, ...] = (),
    setup_commands: tuple[str, ...] = (),
    check_commands: tuple[str, ...] = (),
    budget_eur: float | None = None,
) -> AgentRunResult:
    """Run the coder agent in a fresh MistralSandbox seeded with the branch.

    The agent edits files in place. A post_agent_turn hook extracts the diff from
    the sandbox via git status + file reads. File contents never pass through the
    LLM's structured output.
    """
    from mistralai import agents

    from .agent import CODER_MAX_TURNS, CODER_MODEL, build_coder_agent, project_for_ticket
    from .agent_hooks import BudgetTracker, SessionTracker
    from .fc_check import FC_CHECK_PATH, render_fc_check_script
    from .sandbox_diff import SandboxDiffExtractor

    project = project_for_ticket(ticket)
    rust_setup = "rustup component add rustfmt clippy\n" if project == "backend" else ""
    setup = (
        "set -e\n"
        f"{rust_setup}"
        f"git clone --depth 1 --branch {branch} "
        f"{_repo_url()} /workspace/fambank\n"
        "cd /workspace/fambank\n"
    )
    for command in setup_commands:
        setup += f"{command}\n"
    if check_commands:
        script = render_fc_check_script(project, check_commands)
        encoded = base64.b64encode(script.encode("utf-8")).decode("ascii")
        setup += f"echo {encoded} | base64 -d > {FC_CHECK_PATH}\n"
        setup += f"chmod +x {FC_CHECK_PATH}\n"
    reporter = usage_reporter or UsageReporter(CODER_MODEL)
    tracker = SessionTracker()
    diff_extractor = SandboxDiffExtractor()
    budget_tracker = BudgetTracker()
    agent = build_coder_agent(
        fix_mode=attempt > 1,
        setup_script=setup,
        project=project,
        usage_reporter=reporter.report,
        session_tracker=tracker,
        diff_extractor=diff_extractor,
        output_model=CoderOutput,
        zone_patterns=zone_patterns,
        deny_patterns=deny_patterns,
        budget_eur=budget_eur,
        budget_tracker=budget_tracker,
    )
    conventions = await read_text_or_empty("AGENTS.md", branch)
    file_tree = await list_repo_files(branch)
    prompt = _coder_prompt(
        spec,
        ticket,
        branch,
        attempt,
        fix_report,
        fc_check=project if check_commands else None,
        conventions=conventions,
        file_tree=file_tree,
    )

    idempotency_key = f"feature-coder-agent/{spec.spec_id}/{ticket.id}/a{attempt}"
    if idempotency_generation:
        idempotency_key += f"/i{idempotency_generation}"
    idempotency_key += f"/{_idempotency_nonce()}"
    result: Any = None
    with _agent_model_key():
        try:
            result = await agent.run(
                prompt,
                output_type=CoderOutput,
                on_event=tracker.on_event,
                idempotency_key=idempotency_key,
            )
            if isinstance(result, (agents.Busy, agents.Running)):
                raise InfraError("infra: coder turn is still running")
            reporter.validate()
            cost_eur = reporter.snapshot().cost_eur
            stop_reason = str(getattr(result, "stop_reason", "") or "")
            if isinstance(result, agents.Failed):
                error = result.error
                message = f"coder agent turn failed: {error.message}"
                if error.retryable or error.code in _AGENT_INFRA_ERROR_CODES:
                    return AgentRunResult(
                        changes=(),
                        report=message,
                        questions="",
                        cost_eur=cost_eur,
                        infrastructure_error=message,
                        stop_reason=stop_reason,
                    )
                raise RuntimeError(message)
            output = getattr(result, "output", None)
            if not isinstance(output, CoderOutput):
                if stop_reason == "iteration_limit":
                    partial_text = str(getattr(result, "text", "") or "")
                    changes = tuple(diff_extractor.changes)
                    return AgentRunResult(
                        changes=changes,
                        report=(
                            f"ITERATION LIMIT: agent exhausted its turn budget "
                            f"({CODER_MAX_TURNS} turns) before completing the ticket.\n\n"
                            f"Partial progress:\n{partial_text}\n\n"
                            f"Files modified so far: {[c.path for c in changes]}"
                        ),
                        questions="",
                        cost_eur=cost_eur,
                        stop_reason=stop_reason,
                    )
                if budget_tracker.exceeded:
                    changes = tuple(diff_extractor.changes)
                    partial_text = str(getattr(result, "text", "") or "")
                    return AgentRunResult(
                        changes=changes,
                        report=(
                            f"{budget_tracker.reason}\n\n"
                            f"Partial progress:\n{partial_text}\n\n"
                            f"Files modified so far: {[c.path for c in changes]}"
                        ),
                        questions="",
                        cost_eur=cost_eur,
                        stop_reason="budget_exhausted",
                    )
                raise RuntimeError(f"coder agent did not return structured output: {result!r}")
            if output.infrastructure_error.strip():
                return AgentRunResult(
                    changes=(),
                    report=output.report,
                    questions="",
                    cost_eur=cost_eur,
                    infrastructure_error=output.infrastructure_error.strip(),
                    stop_reason=stop_reason,
                )
            if diff_extractor.error is not None:
                return AgentRunResult(
                    changes=(),
                    report=output.report,
                    questions=output.questions,
                    cost_eur=cost_eur,
                    infrastructure_error=diff_extractor.error,
                    stop_reason=stop_reason,
                )
            changes = tuple(diff_extractor.changes)
            if not changes and not output.questions.strip():
                return AgentRunResult(
                    changes=(),
                    report=(
                        f"{output.report}\n\n"
                        "CODE FAILURE: agent produced no file changes and no questions. "
                        "The ticket may be too large or the agent did not edit any files."
                    ),
                    questions="",
                    cost_eur=cost_eur,
                    stop_reason=stop_reason,
                )
            return AgentRunResult(
                changes=changes,
                report=output.report,
                questions=output.questions,
                cost_eur=cost_eur,
                stop_reason=stop_reason,
            )
        finally:
            await asyncio.shield(_cancel_agent_session(agent, tracker, result))


def _coder_prompt(
    spec: Spec,
    ticket: Ticket,
    branch: str,
    attempt: int,
    fix_report: str,
    fc_check: str | None = None,
    conventions: str = "",
    file_tree: str = "",
) -> str:
    fix_section = (
        f"\n## Fix mode (attempt {attempt})\nA previous attempt failed slice checks. "
        f"Fix it. Previous report:\n{fix_report}\n"
        if fix_report
        else ""
    )
    done_section = f"Done when: {ticket.done_when}\n" if ticket.done_when else ""
    fc_check_section = (
        f"- Run `fc-check {fc_check}` to run the repo's checks for this project. "
        f"It prints a short summary (pass/fail per step plus failure lines); the full "
        f"log is saved at /tmp/fc-check/{fc_check}.log — grep it for details.\n"
        if fc_check
        else ""
    )
    conventions_section = (
        f"\nRepo conventions (from AGENTS.md):\n{conventions.strip()}\n"
        if conventions.strip()
        else ""
    )
    file_tree_section = (
        f"\nRepo file map (tracked files):\n{file_tree}\n" if file_tree.strip() else ""
    )
    return f"""You are implementing one ticket of spec {spec.spec_id} in the fambank repo.

Spec:
{spec.body}

Ticket {ticket.id}: {ticket.title}
Scope (touch only these areas): {ticket.scope}
{done_section}Branch: {branch} (already cloned at /workspace/fambank, checked out on {branch})
{conventions_section}{file_tree_section}
Rules:
- TDD: write a failing test first, then make it pass, then refactor.
- Never modify protected paths: {", ".join(PROTECTED_PATHS)}.
- Do not commit or push. Edit files in place; the worker reads changes from the sandbox.
- Dependencies and build tools are pre-installed by the sandbox setup.
{fc_check_section}- Some checks may require services absent from the sandbox;
  CI judges the full required suite.
- questions is only for spec ambiguities. For sandbox or tool infrastructure failures,
  use infrastructure_error instead of questions; never add questions.md to the changes.
{fix_section}
When done, answer with the CoderOutput JSON:
report = what you did and the test results,
questions = spec ambiguity questions for the user, else "".
infrastructure_error = sandbox or tool infrastructure failure details, else "".
Do NOT paste file contents in your answer. The worker extracts changes from the sandbox.
"""


async def run_judge(
    spec: Spec,
    ticket: Ticket,
    spec_branch: str,
    ticket_branch: str,
    ci_log: str,
    agent_report: str,
    *,
    usage_reporter: UsageReporter | None = None,
) -> JudgeResult:
    """Run the AI judge on a ticket's diff. Single LLM call, no sandbox."""
    from mistralai import agents

    from .agent_hooks import SessionTracker
    from .review import JUDGE_MODEL, build_judge_agent, build_judge_prompt

    reporter = usage_reporter or UsageReporter(JUDGE_MODEL)
    tracker = SessionTracker()
    agent = build_judge_agent(
        usage_reporter=reporter.report,
        session_tracker=tracker,
        output_model=JudgeOutput,
    )
    diff = await get_diff(spec_branch, ticket_branch)
    prompt = build_judge_prompt(
        spec_body=spec.body,
        ticket_id=ticket.id,
        ticket_title=ticket.title,
        ticket_scope=ticket.scope,
        ticket_done_when=ticket.done_when,
        diff=diff,
        ci_log=ci_log,
        agent_report=agent_report,
    )

    nonce = _idempotency_nonce()
    idempotency_key = f"feature-coder-judge/{spec.spec_id}/{ticket.id}/{ticket_branch}/{nonce}"
    result: Any = None
    with _agent_model_key():
        try:
            result = await agent.run(
                prompt,
                output_type=JudgeOutput,
                on_event=tracker.on_event,
                idempotency_key=idempotency_key,
            )
            if isinstance(result, (agents.Busy, agents.Running)):
                raise InfraError("infra: judge turn is still running")
            reporter.validate()
            cost_eur = reporter.snapshot().cost_eur
            if isinstance(result, agents.Failed):
                error = result.error
                message = f"judge agent turn failed: {error.message}"
                if error.retryable or error.code in _AGENT_INFRA_ERROR_CODES:
                    return JudgeResult(
                        coherent=False,
                        findings=(),
                        feedback=message,
                        cost_eur=cost_eur,
                    )
                raise RuntimeError(message)
            output = getattr(result, "output", None)
            if not isinstance(output, JudgeOutput):
                raise RuntimeError(f"judge did not return structured output: {result!r}")
            return JudgeResult(
                coherent=output.coherent,
                findings=tuple(
                    Finding(
                        severity=f.severity,
                        file=f.file,
                        line=f.line,
                        message=f.message,
                    )
                    for f in output.findings
                ),
                feedback=output.feedback,
                cost_eur=cost_eur,
            )
        finally:
            await asyncio.shield(_cancel_agent_session(agent, tracker, result))


def build_split_prompt(
    *,
    spec_body: str,
    ticket_id: str,
    ticket_title: str,
    ticket_scope: str,
    ticket_zone: str,
    ticket_done_when: str,
    ticket_checks: str,
    agent_report: str,
    stop_reason: str,
    conventions: str = "",
) -> str:
    zone_section = f"Zone: {ticket_zone}\n" if ticket_zone else ""
    conventions_section = (
        f"Repo conventions (from AGENTS.md) — sub-ticket file names and test\n"
        f"conventions MUST follow these (e.g. Angular uses .ts/.html/.spec.ts,\n"
        f"not .tsx):\n{conventions.strip()}\n\n"
        if conventions.strip()
        else ""
    )
    return f"""A coding agent was implementing a ticket but could not finish it.
Stop reason: {stop_reason}

Spec:
{spec_body}

Ticket {ticket_id}: {ticket_title}
Scope: {ticket_scope}
{zone_section}Checks: {ticket_checks}
Done when: {ticket_done_when}

{conventions_section}Agent's partial report:
{agent_report}

Decide whether this ticket should be split into smaller sub-tickets.
Split when the ticket is too large for one agent session (iteration limit)
or the agent's report indicates substantial work remains.

If splitting, produce 2-3 sub-tickets that are:
- Sequential: each builds on the previous one
- Independently completable within ~40 agent turns each
- Together they cover the original done_when
- Each has a focused scope (subset of the original scope)
- suffix must be a single lowercase letter: "a", "b", "c"

If the ticket is reasonably sized and the agent just had a bad session,
set should_split=false with a reason.

Answer with the TicketSplitOutput JSON:
should_split = true/false
reason = why split or not
sub_tickets = list of {{suffix, title, scope, done_when, requires_new_file}}
"""


async def run_split(
    spec: Spec,
    ticket: Ticket,
    agent_report: str,
    stop_reason: str,
    *,
    usage_reporter: UsageReporter | None = None,
    conventions: str = "",
) -> TicketSplitResult:
    """Ask an LLM whether to split a ticket into sub-tickets. Single call, no sandbox."""
    from mistralai import agents

    from .agent_hooks import SessionTracker
    from .review import REVIEW_MODEL, build_ticket_reviewer

    reporter = usage_reporter or UsageReporter(REVIEW_MODEL)
    tracker = SessionTracker()
    agent = build_ticket_reviewer(
        usage_reporter=reporter.report,
        session_tracker=tracker,
        output_model=TicketSplitOutput,
    )
    prompt = build_split_prompt(
        spec_body=spec.body,
        ticket_id=ticket.id,
        ticket_title=ticket.title,
        ticket_scope=ticket.scope,
        ticket_zone=ticket.zone,
        ticket_done_when=ticket.done_when,
        ticket_checks=",".join(ticket.checks) if ticket.checks else "backend",
        agent_report=agent_report,
        stop_reason=stop_reason,
        conventions=conventions,
    )

    nonce = _idempotency_nonce()
    idempotency_key = f"feature-coder-split/{spec.spec_id}/{ticket.id}/{nonce}"
    result: Any = None
    with _agent_model_key():
        try:
            result = await agent.run(
                prompt,
                output_type=TicketSplitOutput,
                on_event=tracker.on_event,
                idempotency_key=idempotency_key,
            )
            if isinstance(result, (agents.Busy, agents.Running)):
                raise InfraError("infra: split turn is still running")
            reporter.validate()
            cost_eur = reporter.snapshot().cost_eur
            if isinstance(result, agents.Failed):
                error = result.error
                message = f"split agent turn failed: {error.message}"
                if error.retryable or error.code in _AGENT_INFRA_ERROR_CODES:
                    return TicketSplitResult(
                        should_split=False,
                        reason=message,
                        cost_eur=cost_eur,
                    )
                raise RuntimeError(message)
            output = getattr(result, "output", None)
            if not isinstance(output, TicketSplitOutput):
                raise RuntimeError(f"split agent did not return structured output: {result!r}")
            return TicketSplitResult(
                should_split=output.should_split,
                reason=output.reason,
                sub_tickets=tuple(
                    SubTicket(
                        suffix=st.suffix,
                        title=st.title,
                        scope=st.scope,
                        done_when=st.done_when,
                        requires_new_file=tuple(st.requires_new_file),
                    )
                    for st in output.sub_tickets
                ),
                cost_eur=cost_eur,
            )
        finally:
            await asyncio.shield(_cancel_agent_session(agent, tracker, result))


async def run_review_axis(
    *,
    axis: str,
    spec: Spec,
    tickets_md: str,
    agents_md: str,
    spec_branch: str,
    verify_log: str,
    usage_reporter: UsageReporter | None = None,
    pr_number: int | None = None,
) -> ReviewAxisResult:
    """Run one spec-level review axis. Single LLM call, no sandbox."""
    from mistralai import agents

    from .agent_hooks import SessionTracker
    from .review import (
        REVIEW_MODEL,
        build_review_prompt,
        build_spec_reviewer,
        build_standards_reviewer,
    )

    reporter = usage_reporter or UsageReporter(REVIEW_MODEL)
    tracker = SessionTracker()
    if axis == "standards":
        agent = build_standards_reviewer(
            usage_reporter=reporter.report,
            session_tracker=tracker,
            output_model=ReviewOutput,
        )
    elif axis == "spec":
        agent = build_spec_reviewer(
            usage_reporter=reporter.report,
            session_tracker=tracker,
            output_model=ReviewOutput,
        )
    else:
        raise ValueError(f"unknown axis: {axis}")

    if pr_number is not None:
        diff = await get_pr_diff(pr_number)
    else:
        diff = await get_diff(BASE_BRANCH, spec_branch)
    prompt = build_review_prompt(
        spec_body=spec.body,
        tickets_md=tickets_md,
        agents_md=agents_md,
        diff=diff,
        verify_log=verify_log,
    )

    nonce = _idempotency_nonce()
    idempotency_key = f"feature-coder-review-{axis}/{spec.spec_id}/{spec_branch}/{nonce}"
    result: Any = None
    with _agent_model_key():
        try:
            result = await agent.run(
                prompt,
                output_type=ReviewOutput,
                on_event=tracker.on_event,
                idempotency_key=idempotency_key,
            )
            if isinstance(result, (agents.Busy, agents.Running)):
                raise InfraError(f"infra: {axis} review turn is still running")
            reporter.validate()
            cost_eur = reporter.snapshot().cost_eur
            if isinstance(result, agents.Failed):
                error = result.error
                message = f"{axis} review turn failed: {error.message}"
                if error.retryable or error.code in _AGENT_INFRA_ERROR_CODES:
                    return ReviewAxisResult(
                        axis=axis,
                        findings=(),
                        summary=message,
                        cost_eur=cost_eur,
                    )
                raise RuntimeError(message)
            output = getattr(result, "output", None)
            if not isinstance(output, ReviewOutput):
                raise RuntimeError(f"{axis} review did not return structured output: {result!r}")
            return ReviewAxisResult(
                axis=axis,
                findings=tuple(
                    Finding(
                        severity=f.severity,
                        file=f.file,
                        line=f.line,
                        message=f.message,
                    )
                    for f in output.findings
                ),
                summary=output.summary,
                cost_eur=cost_eur,
            )
        finally:
            await asyncio.shield(_cancel_agent_session(agent, tracker, result))


async def post_pr_comment(pr_url: str, body: str) -> None:
    """Post a comment on a GitHub PR. pr_url is the full HTTPS URL."""
    parts = pr_url.rstrip("/").split("/")
    try:
        number = int(parts[-1])
    except (ValueError, IndexError) as error:
        raise GitHubHardError(
            f"invalid PR URL for comment: {pr_url}",
            status_code=0,
            body_excerpt="",
        ) from error
    await _rest(
        "POST",
        f"/repos/{TARGET_REPO}/issues/{number}/comments",
        json={"body": body},
    )


def _pr_number(pr_url: str) -> int:
    parts = pr_url.rstrip("/").split("/")
    try:
        return int(parts[-1])
    except (ValueError, IndexError) as error:
        raise GitHubHardError(
            f"invalid PR URL: {pr_url}",
            status_code=0,
            body_excerpt="",
        ) from error


async def get_pr_head_branch(pr_number: int) -> str:
    """Get the head branch name of a PR."""
    response = await _rest("GET", f"/repos/{TARGET_REPO}/pulls/{pr_number}")
    data = response.json()
    head = data.get("head", {})
    ref = head.get("ref", "")
    if not ref:
        raise GitHubHardError(
            f"PR #{pr_number} has no head branch",
            status_code=0,
            body_excerpt="",
        )
    return str(ref)


async def get_pr_base_branch(pr_number: int) -> str:
    """Get the base branch name of a PR."""
    response = await _rest("GET", f"/repos/{TARGET_REPO}/pulls/{pr_number}")
    data = response.json()
    base = data.get("base", {})
    ref = base.get("ref", "")
    if not ref:
        raise GitHubHardError(
            f"PR #{pr_number} has no base branch",
            status_code=0,
            body_excerpt="",
        )
    return str(ref)


async def approve_pr(pr_url: str, body: str) -> None:
    """Approve a GitHub PR via the reviews API."""
    number = _pr_number(pr_url)
    await _rest(
        "POST",
        f"/repos/{TARGET_REPO}/pulls/{number}/reviews",
        json={"event": "APPROVE", "body": body},
    )


async def merge_pr(pr_url: str) -> None:
    """Merge a GitHub PR with a merge commit."""
    number = _pr_number(pr_url)
    await _rest(
        "PUT",
        f"/repos/{TARGET_REPO}/pulls/{number}/merge",
        json={"merge_method": "merge"},
    )


async def run_approver(
    *,
    spec: Spec,
    tickets_md: str,
    spec_branch: str,
    standards_summary: str,
    standards_findings: str,
    spec_summary: str,
    spec_findings: str,
    danger_level: str,
    danger_reasons: str,
    ci_state: str,
    auto_merge: bool,
    usage_reporter: UsageReporter | None = None,
    pr_number: int | None = None,
) -> ApproverResult:
    """Run the AI approver. Single LLM call, no sandbox."""
    from mistralai import agents

    from .agent_hooks import SessionTracker
    from .review import APPROVER_MODEL, build_approver_agent, build_approver_prompt

    reporter = usage_reporter or UsageReporter(APPROVER_MODEL)
    tracker = SessionTracker()
    agent = build_approver_agent(
        usage_reporter=reporter.report,
        session_tracker=tracker,
        output_model=ApproverOutput,
    )
    if pr_number is not None:
        diff = await get_pr_diff(pr_number)
    else:
        diff = await get_diff(BASE_BRANCH, spec_branch)
    prompt = build_approver_prompt(
        spec_body=spec.body,
        tickets_md=tickets_md,
        diff=diff,
        standards_summary=standards_summary,
        standards_findings=standards_findings,
        spec_summary=spec_summary,
        spec_findings=spec_findings,
        danger_level=danger_level,
        danger_reasons=danger_reasons,
        ci_state=ci_state,
        auto_merge=auto_merge,
    )

    nonce = _idempotency_nonce()
    idempotency_key = f"feature-coder-approver/{spec.spec_id}/{spec_branch}/{nonce}"
    result: Any = None
    with _agent_model_key():
        try:
            result = await agent.run(
                prompt,
                output_type=ApproverOutput,
                on_event=tracker.on_event,
                idempotency_key=idempotency_key,
            )
            if isinstance(result, (agents.Busy, agents.Running)):
                raise InfraError("infra: approver turn is still running")
            reporter.validate()
            cost_eur = reporter.snapshot().cost_eur
            if isinstance(result, agents.Failed):
                error = result.error
                message = f"approver turn failed: {error.message}"
                if error.retryable or error.code in _AGENT_INFRA_ERROR_CODES:
                    return ApproverResult(
                        approved=False,
                        merged=False,
                        comments=message,
                        cost_eur=cost_eur,
                    )
                raise RuntimeError(message)
            output = getattr(result, "output", None)
            if not isinstance(output, ApproverOutput):
                raise RuntimeError(f"approver did not return structured output: {result!r}")
            return ApproverResult(
                approved=output.approved,
                merged=False,
                comments=output.comments,
                cost_eur=cost_eur,
            )
        finally:
            await asyncio.shield(_cancel_agent_session(agent, tracker, result))


async def create_issue(
    title: str,
    body: str,
    labels: list[str] | None = None,
) -> str:
    """Create a GitHub issue. Returns the issue URL."""
    payload: dict[str, Any] = {"title": title, "body": body}
    if labels:
        payload["labels"] = labels
    response = await _rest(
        "POST",
        f"/repos/{TARGET_REPO}/issues",
        json=payload,
    )
    data = response.json()
    html_url = data.get("html_url", "")
    if not html_url:
        raise GitHubHardError(
            "issue creation returned no html_url",
            status_code=0,
            body_excerpt="",
        )
    return str(html_url)


async def run_ticket_review(
    *,
    spec: Spec,
    tickets_md: str,
    usage_reporter: UsageReporter | None = None,
) -> TicketReviewResult:
    """Run the AI ticket reviewer. Single LLM call, no sandbox."""
    from mistralai import agents

    from .agent_hooks import SessionTracker
    from .review import REVIEW_MODEL, build_ticket_review_prompt, build_ticket_reviewer

    reporter = usage_reporter or UsageReporter(REVIEW_MODEL)
    tracker = SessionTracker()
    agent = build_ticket_reviewer(
        usage_reporter=reporter.report,
        session_tracker=tracker,
        output_model=TicketReviewOutput,
    )
    prompt = build_ticket_review_prompt(
        spec_body=spec.body,
        tickets_md=tickets_md,
    )

    content_hash = hashlib.sha256(tickets_md.encode()).hexdigest()[:12]
    nonce = _idempotency_nonce()
    idempotency_key = f"feature-coder-ticket-review/{spec.spec_id}/{content_hash}/{nonce}"
    result: Any = None
    with _agent_model_key():
        try:
            result = await agent.run(
                prompt,
                output_type=TicketReviewOutput,
                on_event=tracker.on_event,
                idempotency_key=idempotency_key,
            )
            if isinstance(result, (agents.Busy, agents.Running)):
                raise InfraError("infra: ticket review turn is still running")
            reporter.validate()
            cost_eur = reporter.snapshot().cost_eur
            if isinstance(result, agents.Failed):
                error = result.error
                message = f"ticket review turn failed: {error.message}"
                if error.retryable or error.code in _AGENT_INFRA_ERROR_CODES:
                    return TicketReviewResult(
                        approved=False,
                        feedback=message,
                        cost_eur=cost_eur,
                    )
                raise RuntimeError(message)
            output = getattr(result, "output", None)
            if not isinstance(output, TicketReviewOutput):
                raise RuntimeError(f"ticket review did not return structured output: {result!r}")
            return TicketReviewResult(
                approved=output.approved,
                feedback=output.feedback,
                cost_eur=cost_eur,
            )
        finally:
            await asyncio.shield(_cancel_agent_session(agent, tracker, result))
