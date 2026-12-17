"""All side effects of the chain live here: GitHub REST I/O and sandbox runs.

GitHub access has two interchangeable backends:
- env GITHUB_TOKEN (fine-grained PAT, fambank contents+PRs only) via plain httpx;
- otherwise the platform-resolved `github_app` connector credential, reached
  through the Workflows connectors gateway (used by the deployed worker).
Sandbox runs use mistralai-agents with a MistralSandbox; the sandbox clones
the target repo on the ticket branch.
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

import httpx
from pydantic import BaseModel

from .constants import BASE_BRANCH, PROTECTED_PATHS, TARGET_REPO
from .models import AgentRunResult, ChecksResult, Spec, Ticket

CODER_MODEL = os.environ.get("CODER_MODEL", "mistral-large-4-0")
PRICE_EUR_PER_1M_TOKENS = float(os.environ.get("CODER_PRICE_EUR_PER_1M_TOKENS", "3.0"))
SANDBOX_IMAGE = os.environ.get("CODER_SANDBOX_IMAGE", "")
GITHUB_API = "https://api.github.com"


class GitHubError(RuntimeError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"GitHub {status}: {message}")
        self.status = status


def _env_token() -> str | None:
    return os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")


async def _request(method: str, path: str, **kwargs: Any) -> httpx.Response:
    """One GitHub REST call, via env PAT or the connectors gateway."""
    token = _env_token()
    if token:
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
        async with httpx.AsyncClient(base_url=GITHUB_API, headers=headers, timeout=60) as client:
            return await client.request(method, path, **kwargs)
    from mistralai.workflows.core.auth import RunAs
    from mistralai.workflows.plugins.mistralai.connectors.gateway import open_gateway_http_client

    async with open_gateway_http_client(
        "github_app", credentials_name=None, run_as=RunAs.AUTO
    ) as client:
        base = str(client.base_url).rstrip("/")
        url = path if path.startswith("http") else f"{base}{path}"
        return await client.request(method, url, **kwargs)


async def _gh(method: str, path: str, **kwargs: Any) -> Any:
    resp = await _request(method, path, **kwargs)
    if resp.status_code >= 400:
        raise GitHubError(resp.status_code, resp.text[:300])
    return resp.json() if resp.content else None


async def read_text(path: str, branch: str = BASE_BRANCH) -> str:
    import base64

    data = await _gh("GET", f"/repos/{TARGET_REPO}/contents/{path}", params={"ref": branch})
    return str(base64.b64decode(data["content"]).decode("utf-8"))


async def write_text(path: str, content: str, branch: str, message: str) -> str:
    """Create or update a file on a branch. Idempotent for identical content."""
    import base64

    full = f"/repos/{TARGET_REPO}/contents/{path}"
    existing = await _request("GET", full, params={"ref": branch})
    payload: dict[str, Any] = {
        "message": message,
        "content": base64.b64encode(content.encode()).decode(),
        "branch": branch,
    }
    if existing.status_code == 200:
        current = base64.b64decode(existing.json()["content"]).decode("utf-8")
        if current == content:
            return str(existing.json()["sha"])
        payload["sha"] = str(existing.json()["sha"])
    elif existing.status_code != 404:
        raise GitHubError(existing.status_code, existing.text[:300])
    data = await _gh("PUT", full, json=payload)
    return str(data["commit"]["sha"])


async def ensure_branch(base: str, branch: str) -> None:
    """Create branch from base if missing. Idempotent."""
    if branch == base:
        return
    resp = await _request("GET", f"/repos/{TARGET_REPO}/branches/{branch}")
    if resp.status_code == 200:
        return
    if resp.status_code != 404:
        raise GitHubError(resp.status_code, resp.text[:300])
    ref = await _gh("GET", f"/repos/{TARGET_REPO}/git/ref/heads/{base}")
    await _gh(
        "POST",
        f"/repos/{TARGET_REPO}/git/refs",
        json={"ref": f"refs/heads/{branch}", "sha": ref["object"]["sha"]},
    )


async def fast_forward(target_branch: str, source_branch: str) -> None:
    """Point target_branch at source_branch's head (sequential tickets only)."""
    ref = await _gh("GET", f"/repos/{TARGET_REPO}/git/ref/heads/{source_branch}")
    await _gh(
        "PATCH",
        f"/repos/{TARGET_REPO}/git/refs/heads/{target_branch}",
        json={"sha": ref["object"]["sha"], "force": False},
    )


async def changed_files(base: str, head: str) -> list[str]:
    data = await _gh("GET", f"/repos/{TARGET_REPO}/compare/{base}...{head}")
    return [f["filename"] for f in data.get("files", [])]


def protected_paths_untouched(files: list[str]) -> bool:
    return not any(f == p or f.startswith(p) for f in files for p in PROTECTED_PATHS)


async def open_pr(head: str, base: str, title: str, body: str) -> str:
    """Open a PR head->base, or return the existing open one. Idempotent."""
    owner = TARGET_REPO.split("/", 1)[0]
    existing = await _gh(
        "GET",
        f"/repos/{TARGET_REPO}/pulls",
        params={"state": "open", "head": f"{owner}:{head}"},
    )
    if existing:
        return str(existing[0]["html_url"])
    pr = await _gh(
        "POST",
        f"/repos/{TARGET_REPO}/pulls",
        json={"title": title, "body": body, "head": head, "base": base},
    )
    return str(pr["html_url"])


def _usage_total_tokens(events: list[Any]) -> int:
    total = 0
    for event in events:
        usage = getattr(event, "usage", None)
        if usage is None:
            continue
        total += int(getattr(usage, "total_tokens", 0) or 0)
    return total


def _cost_eur(tokens: int) -> float:
    return tokens * PRICE_EUR_PER_1M_TOKENS / 1_000_000.0


def _clone_setup_script(branch: str) -> str:
    repo_url = f"https://github.com/{TARGET_REPO}.git"
    return (
        "set -e\n"
        f"git clone --depth 1 --branch {branch} {repo_url} /workspace/fambank\n"
        "cd /workspace/fambank\n"
        "git config user.name 'feature-coder'\n"
        "git config user.email 'feature-coder@mistral.ai'\n"
    )


def run_agent_in_sandbox(
    spec: Spec, ticket: Ticket, branch: str, attempt: int, fix_report: str
) -> AgentRunResult:
    """Run the coder agent in a fresh MistralSandbox seeded with the branch."""
    from .agent import build_coder_agent

    class CoderOutput(BaseModel):
        commit_sha: str
        report: str
        questions: str = ""

    agent = build_coder_agent(fix_mode=attempt > 1, setup_script=_clone_setup_script(branch))
    prompt = _coder_prompt(spec, ticket, branch, attempt, fix_report)
    events: list[Any] = []

    async def on_event(event: Any) -> None:
        events.append(event)

    result = asyncio.run(agent.run(prompt, output_type=CoderOutput, on_event=on_event))
    output = getattr(result, "output", None)
    if output is None or not isinstance(output, CoderOutput):
        raise RuntimeError(f"coder agent did not return structured output: {result!r}")
    return AgentRunResult(
        commit_sha=output.commit_sha,
        report=output.report,
        questions=output.questions,
        cost_eur=_cost_eur(_usage_total_tokens(events)),
    )


def run_slice_checks(branch: str) -> ChecksResult:
    """Boot Postgres and run fmt/clippy/test in a fresh sandbox on the branch."""
    from mistralai import agents

    class ChecksOutput(BaseModel):
        ok: bool
        log: str

    setup = _clone_setup_script(branch) + (
        "cd /workspace/fambank\n"
        "(command -v pg_ctlcluster >/dev/null 2>&1 && service postgresql start) || true\n"
        "command -v psql >/dev/null 2>&1 || "
        "(apt-get update -qq && apt-get install -y -qq postgresql) || true\n"
        "service postgresql start || true\n"
    )
    sandbox = agents.MistralSandbox(network=agents.Network.all(), setup_script=setup)
    if SANDBOX_IMAGE:
        sandbox = agents.MistralSandbox(
            image=SANDBOX_IMAGE, network=agents.Network.all(), setup_script=setup
        )
    verifier = agents.Agent(
        model=CODER_MODEL,
        name="slice-checker",
        instructions=(
            "You verify a ticket branch. Run exactly: cargo fmt --all -- --check, "
            "cargo clippy --workspace --all-targets -- -D warnings, "
            "cargo test --workspace (boot Postgres first if tests need it). "
            "Then answer with the ChecksOutput JSON: ok=true only if all three pass."
        ),
        max_iterations=8,
        environment=sandbox,
    )
    result = asyncio.run(verifier.run("Verify the branch now.", output_type=ChecksOutput))
    output = getattr(result, "output", None)
    if output is None or not isinstance(output, ChecksOutput):
        return ChecksResult(ok=False, log=f"verifier produced no output: {result!r}")
    return ChecksResult(ok=output.ok, log=output.log)


def _coder_prompt(spec: Spec, ticket: Ticket, branch: str, attempt: int, fix_report: str) -> str:
    fix_section = (
        f"\n## Fix mode (attempt {attempt})\nA previous attempt failed slice checks. "
        f"Fix it. Previous report:\n{fix_report}\n"
        if fix_report
        else ""
    )
    return f"""You are implementing one ticket of spec {spec.spec_id} in the fambank repo.

Spec:
{spec.body}

Ticket {ticket.id}: {ticket.title}
Scope (touch only these areas): {ticket.scope}
Branch: {branch} (already cloned at /workspace/fambank, checked out on {branch})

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
