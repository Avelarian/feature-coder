"""All side effects of the chain live here: GitHub I/O and sandbox runs.

GitHub access, two interchangeable backends:
- env GITHUB_TOKEN (fine-grained PAT, fambank contents+PRs only) via REST;
- otherwise the platform-resolved `github_app` connector credential: MCP
  tool calls for reads and pull requests (via a ConnectorClient injected with
  Depends), and git operations inside a MistralSandbox with a GitHubBinding
  (the only sanctioned write path for branches/files).

Sandbox runs use mistralai-agents with a MistralSandbox; the coder sandbox is
seeded with a clone of the ticket branch and bound to the target repo.
"""

from __future__ import annotations

import base64
import os
from typing import TYPE_CHECKING, Any

import httpx
from pydantic import BaseModel

from .constants import BASE_BRANCH, PROTECTED_PATHS, TARGET_REPO
from .models import AgentRunResult, ChecksResult, Spec, Ticket

if TYPE_CHECKING:
    from mistralai.workflows.plugins.mistralai.connectors import ConnectorClient

CODER_MODEL = os.environ.get("CODER_MODEL", "mistral-large-4-0")
PRICE_EUR_PER_1M_TOKENS = float(os.environ.get("CODER_PRICE_EUR_PER_1M_TOKENS", "3.0"))
SANDBOX_IMAGE = os.environ.get("CODER_SANDBOX_IMAGE", "")
GITHUB_API = "https://api.github.com"
OWNER, REPO = TARGET_REPO.split("/", 1)


class GitHubError(RuntimeError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"GitHub {status}: {message}")
        self.status = status


def _env_token() -> str | None:
    return os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")


async def _rest(method: str, path: str, **kwargs: Any) -> httpx.Response:
    token = _env_token()
    if not token:
        raise GitHubError(401, "no GITHUB_TOKEN and no connector client")
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    async with httpx.AsyncClient(base_url=GITHUB_API, headers=headers, timeout=60) as client:
        return await client.request(method, path, **kwargs)


async def _mcp(gh: ConnectorClient | None, tool: str, args: dict[str, Any]) -> Any:
    if gh is None:
        raise GitHubError(401, "connector client not injected")
    return await gh.call_tool(tool, args)


async def _gh_read(gh: ConnectorClient | None, path: str, branch: str) -> Any:
    """Read a repo file: REST via env PAT, or the github_app connector tool."""
    if _env_token():
        resp = await _rest("GET", f"/repos/{TARGET_REPO}/contents/{path}", params={"ref": branch})
        if resp.status_code >= 400:
            raise GitHubError(resp.status_code, resp.text[:300])
        return resp.json()
    return await _mcp(
        gh, "get_file_contents", {"owner": OWNER, "repo": REPO, "path": path, "ref": branch}
    )


async def read_text(gh: ConnectorClient | None, path: str, branch: str = BASE_BRANCH) -> str:
    data = await _gh_read(gh, path, branch)
    content = data.get("content", "")
    if data.get("encoding") == "base64":
        return base64.b64decode(content).decode("utf-8")
    return str(content)


async def _run_git_script(script: str) -> str:
    """Run a git script in a fresh MistralSandbox bound to the target repo."""
    from mistralai import agents

    runner = agents.Agent(
        model=CODER_MODEL,
        name="gitops",
        instructions=(
            "You are a precise shell operator with git access to the target repo. "
            "Run the user's shell script exactly, then reply with its full combined output."
        ),
        max_iterations=8,
        environment=agents.MistralSandbox(
            network=agents.Network.all(),
            header_bindings=[agents.GitHubBinding(repos=(TARGET_REPO,))],
        ),
    )
    result = await runner.run(
        f"Run this shell script exactly and report its full output:\n```\n{script}\n```"
    )
    return str(result.text or "")


def _clone(branch: str) -> str:
    return (
        "set -e\n"
        f"git clone --depth 50 --branch {branch} https://github.com/{TARGET_REPO}.git /tmp/r\n"
        "cd /tmp/r\n"
        "git config user.email 'feature-coder@mistral.ai'\n"
        "git config user.name 'feature-coder'\n"
    )


async def write_text(
    gh: ConnectorClient | None, path: str, content: str, branch: str, message: str
) -> str:
    """Create/update a file on a branch and push. Idempotent for identical content."""
    script = (
        _clone(branch)
        + f"git checkout -B {branch} origin/{branch}\n"
        + f"mkdir -p $(dirname {path})\n"
        + f"cat > {path} <<'GITIO_EOF'\n{content}\nGITIO_EOF\n"
        + "if git diff --quiet; then echo UNCHANGED; else\n"
        + f"git add {path} && git commit -m {message!r} && git push origin {branch}\n"
        + "git rev-parse HEAD\nfi\n"
    )
    out = await _run_git_script(script)
    if "UNCHANGED" in out:
        ref = await _gh_read(gh, path, branch)
        return str(ref.get("sha", ""))
    return out.strip().splitlines()[-1] if out.strip() else ""


async def ensure_branch(gh: ConnectorClient | None, base: str, branch: str) -> None:
    if branch == base:
        return
    script = (
        f"git clone --depth 1 --branch {base} https://github.com/{TARGET_REPO}.git /tmp/r\n"
        "cd /tmp/r\n"
        f"git checkout -b {branch} && git push origin {branch}\n"
        f"git ls-remote --exit-code origin refs/heads/{branch} && echo EXISTS || "
        f"(git checkout -b {branch} && git push origin {branch})\n"
    )
    await _run_git_script(script)


async def fast_forward(gh: ConnectorClient | None, target_branch: str, source_branch: str) -> None:
    script = (
        _clone(source_branch)
        + f"git fetch --depth 50 origin {target_branch}\n"
        + f"git push origin HEAD:{target_branch}\n"
    )
    await _run_git_script(script)


async def changed_files(gh: ConnectorClient | None, base: str, head: str) -> list[str]:
    script = (
        f"git clone https://github.com/{TARGET_REPO}.git /tmp/r\n"
        "cd /tmp/r\n"
        f"git fetch --depth 50 origin {base} {head}\n"
        f"git diff --name-only origin/{base}...origin/{head}\n"
    )
    out = await _run_git_script(script)
    return [
        line.strip()
        for line in out.splitlines()
        if line.strip() and not line.startswith("Run this")
    ]


def protected_paths_untouched(files: list[str]) -> bool:
    return not any(f == p or f.startswith(p) for f in files for p in PROTECTED_PATHS)


async def open_pr(gh: ConnectorClient | None, head: str, base: str, title: str, body: str) -> str:
    """Open a PR head->base, or return the existing open one. Idempotent."""
    if _env_token():
        resp = await _rest(
            "GET",
            f"/repos/{TARGET_REPO}/pulls",
            params={"state": "open", "head": f"{OWNER}:{head}"},
        )
        if resp.status_code >= 400:
            raise GitHubError(resp.status_code, resp.text[:300])
        existing = resp.json()
        if existing:
            return str(existing[0]["html_url"])
        resp = await _rest(
            "POST",
            f"/repos/{TARGET_REPO}/pulls",
            json={"title": title, "body": body, "head": head, "base": base},
        )
        if resp.status_code >= 400:
            raise GitHubError(resp.status_code, resp.text[:300])
        return str(resp.json()["html_url"])
    prs = await _mcp(gh, "list_pull_requests", {"owner": OWNER, "repo": REPO, "state": "open"})
    for pr in prs if isinstance(prs, list) else prs.get("pull_requests", []):
        if pr.get("head", {}).get("ref") == head:
            return str(pr["html_url"])
    pr = await _mcp(
        gh,
        "create_pull_request",
        {"owner": OWNER, "repo": REPO, "title": title, "body": body, "head": head, "base": base},
    )
    return str(pr["html_url"])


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
        f"https://github.com/{TARGET_REPO}.git /workspace/fambank\n"
        "cd /workspace/fambank\n"
        "git config user.email 'feature-coder@mistral.ai'\n"
        "git config user.name 'feature-coder'\n"
    )
    agent = build_coder_agent(fix_mode=attempt > 1, setup_script=setup, push_repo=True)
    prompt = _coder_prompt(spec, ticket, branch, attempt, fix_report)
    events: list[Any] = []

    async def on_event(event: Any) -> None:
        events.append(event)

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


async def run_slice_checks(branch: str) -> ChecksResult:
    """Boot Postgres and run fmt/clippy/test in a fresh sandbox on the branch."""
    from mistralai import agents

    class ChecksOutput(BaseModel):
        ok: bool
        log: str

    setup = (
        _clone_setup(branch)
        + "(command -v pg_ctlcluster >/dev/null 2>&1 && service postgresql start) || true\n"
        "command -v psql >/dev/null 2>&1 || "
        "(apt-get update -qq && apt-get install -y -qq postgresql) || true\n"
        "service postgresql start || true\n"
    )
    sandbox = agents.MistralSandbox(
        network=agents.Network.all(),
        header_bindings=[agents.GitHubBinding(repos=(TARGET_REPO,))],
        setup_script=setup,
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
    result = await verifier.run("Verify the branch now.", output_type=ChecksOutput)
    output = getattr(result, "output", None)
    if output is None or not isinstance(output, ChecksOutput):
        return ChecksResult(ok=False, log=f"verifier produced no output: {result!r}")
    return ChecksResult(ok=output.ok, log=output.log)


def _clone_setup(branch: str) -> str:
    return (
        "set -e\n"
        f"git clone --depth 1 --branch {branch} "
        f"https://github.com/{TARGET_REPO}.git /workspace/fambank\n"
        "cd /workspace/fambank\n"
    )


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
