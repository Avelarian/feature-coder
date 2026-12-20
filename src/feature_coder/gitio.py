"""GitHub REST I/O and coding-agent sandbox runs.

Worker reads, writes, branch operations, and PR management use GitHub REST with
`GITHUB_TOKEN`. The coding sandbox uses a public clone URL and GitHubBinding for
its own clone/push; no credential is embedded in its setup script or prompt.
"""

from __future__ import annotations

import base64
import contextlib
import os
from typing import Any
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel

from .constants import BASE_BRANCH, PROTECTED_PATHS, TARGET_REPO
from .errors import (
    GitHubHardError,
    GitHubInfraError,
    GitHubVerificationError,
    MissingGitHubTokenError,
)
from .models import AgentRunResult, CheckRun, Spec, Ticket

GITHUB_API = "https://api.github.com"
PRICE_EUR_PER_1M_TOKENS = float(os.environ.get("CODER_PRICE_EUR_PER_1M_TOKENS", "3.0"))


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


async def ensure_branch(base: str, branch: str) -> None:
    """Create a branch from base if missing and verify its ref."""
    if branch == base:
        return

    existing: httpx.Response | None
    try:
        existing = await _rest("GET", f"/repos/{TARGET_REPO}/branches/{branch}")
    except GitHubHardError as error:
        if error.status_code != 404:
            raise
        existing = None
    if existing is not None:
        return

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


async def fast_forward(target_branch: str, source_branch: str) -> None:
    """Point target_branch at source_branch's head and verify the result."""
    source = await _rest("GET", f"/repos/{TARGET_REPO}/git/ref/heads/{source_branch}")
    expected_sha = _ref_sha(source)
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
    """Return whether any ticket attempt head is contained in spec_branch."""
    prefix = f"ticket/{spec_id}-{ticket_id}-a"
    response = await _rest(
        "GET",
        f"/repos/{TARGET_REPO}/branches",
        params={"per_page": 100},
    )
    candidates = [branch["name"] for branch in response.json() if branch["name"].startswith(prefix)]
    for branch in sorted(candidates, reverse=True):
        comparison = await _rest(
            "GET",
            f"/repos/{TARGET_REPO}/compare/{spec_branch}...{branch}",
        )
        if comparison.json().get("status") in ("behind", "identical"):
            return True
    return False


def protected_paths_untouched(files: list[str]) -> bool:
    return not any(f == p or f.startswith(p) for f in files for p in PROTECTED_PATHS)


async def open_pr(head: str, base: str, title: str, body: str) -> str:
    """Create or update a PR and return its validated URL."""
    owner = TARGET_REPO.split("/", 1)[0]
    existing = await _rest(
        "GET",
        f"/repos/{TARGET_REPO}/pulls",
        params={"state": "open", "head": f"{owner}:{head}"},
    )
    pulls = existing.json()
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


def _usage_total_tokens(events: list[Any]) -> int:
    total = 0
    for event in events:
        usage = getattr(event, "usage", None)
        if usage is not None:
            total += int(getattr(usage, "total_tokens", 0) or 0)
    return total


def _cost_eur(tokens: int) -> float:
    return tokens * PRICE_EUR_PER_1M_TOKENS / 1_000_000.0


async def run_agent_in_sandbox(
    spec: Spec, ticket: Ticket, branch: str, attempt: int, fix_report: str
) -> AgentRunResult:
    """Run the coder agent in a fresh MistralSandbox seeded with the branch."""
    from .agent import build_coder_agent

    class CoderOutput(BaseModel):
        commit_sha: str
        report: str
        questions: str = ""

    setup = (
        "set -e\n"
        f"git clone --depth 1 --branch {branch} "
        f"{_repo_url()} /workspace/fambank\n"
        "cd /workspace/fambank\n"
        "git config user.email 'feature-coder@mistral.ai'\n"
        "git config user.name 'feature-coder'\n"
    )
    agent = build_coder_agent(fix_mode=attempt > 1, setup_script=setup, push_repo=True)
    prompt = _coder_prompt(spec, ticket, branch, attempt, fix_report)
    events: list[Any] = []

    async def on_event(event: Any) -> None:
        events.append(event)

    with _agent_model_key():
        result = await agent.run(prompt, output_type=CoderOutput, on_event=on_event)
    output = getattr(result, "output", None)
    if output is None or not isinstance(output, CoderOutput):
        raise RuntimeError(f"coder agent did not return structured output: {result!r}")
    return AgentRunResult(
        commit_sha=output.commit_sha,
        report=output.report,
        questions=output.questions,
        cost_eur=_cost_eur(_usage_total_tokens(events)),
    )


def _coder_prompt(spec: Spec, ticket: Ticket, branch: str, attempt: int, fix_report: str) -> str:
    fix_section = (
        f"\n## Fix mode (attempt {attempt})\nA previous attempt failed slice checks. "
        f"Fix it. Previous report:\n{fix_report}\n"
        if fix_report
        else ""
    )
    done_section = f"Done when: {ticket.done_when}\n" if ticket.done_when else ""
    return f"""You are implementing one ticket of spec {spec.spec_id} in the fambank repo.

Spec:
{spec.body}

Ticket {ticket.id}: {ticket.title}
Scope (touch only these areas): {ticket.scope}
{done_section}Branch: {branch} (already cloned at /workspace/fambank, checked out on {branch})

Rules:
- TDD: write a failing test first, then make it pass, then refactor.
- Never modify protected paths: {", ".join(PROTECTED_PATHS)}.
- Never push to the default branch. Commit and push on {branch} only.
- If the ticket is ambiguous, write your questions to specs/{spec.spec_id}/questions.md.
{fix_section}
When done, commit and push {branch}, then answer with the CoderOutput JSON:
commit_sha = full HEAD commit SHA, report = what you did and test results,
questions = content of questions.md if you wrote one, else "".
"""
