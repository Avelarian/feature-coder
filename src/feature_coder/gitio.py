"""All side effects of the chain live here: GitHub I/O and sandbox runs.

All GitHub operations run inside a fresh MistralSandbox whose GitHubBinding
injects the session user's GitHub credential (git and gh work there). This is
the only sanctioned write path for branches/files; the deployed worker needs
the `cloud_user` role for sandboxes. Reads (spec, tickets, diffs) and PR
management use the same sandbox via git/gh.

Sandbox runs use mistralai-agents; the coder sandbox is seeded with a clone
of the ticket branch and bound to the target repo.
"""

from __future__ import annotations

import contextlib
import os
import shlex
from typing import Any

import httpx
from pydantic import BaseModel

from .constants import BASE_BRANCH, PROTECTED_PATHS, TARGET_REPO
from .models import AgentRunResult, CheckStatus, Spec, Ticket

CODER_MODEL = os.environ.get("CODER_MODEL", "mistral-large-4-0")
GITHUB_API = "https://api.github.com"


def _env_token() -> str | None:
    return os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")


@contextlib.contextmanager
def _agent_model_key() -> Any:
    """Point mistralai-agents at AGENT_API_KEY (model access) when bound.

    The deployment's service-account key can call the Workflows API but not
    /v1/models, so sandbox agent runs need the user's model key.
    """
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
    if not token:
        raise RuntimeError("no GITHUB_TOKEN")
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    async with httpx.AsyncClient(base_url=GITHUB_API, headers=headers, timeout=60) as client:
        return await client.request(method, path, **kwargs)


PRICE_EUR_PER_1M_TOKENS = float(os.environ.get("CODER_PRICE_EUR_PER_1M_TOKENS", "3.0"))
SANDBOX_IMAGE = os.environ.get("CODER_SANDBOX_IMAGE", "")


async def _run_git_script(script: str) -> str:
    """Run a git/gh script in a fresh MistralSandbox bound to the target repo."""
    from mistralai import agents

    runner = agents.Agent(
        model=CODER_MODEL,
        name="gitops",
        instructions=(
            "You are a precise shell operator with git and gh access to the target repo. "
            "Run the user's shell script exactly, then reply with its full combined output."
        ),
        max_iterations=8,
        environment=(
            agents.MistralSandbox(
                image=SANDBOX_IMAGE,
                network=agents.Network.all(),
                header_bindings=(
                    [agents.GitHubBinding(repos=(TARGET_REPO,))] if not _env_token() else []
                ),
            )
            if SANDBOX_IMAGE
            else agents.MistralSandbox(
                network=agents.Network.all(),
                header_bindings=(
                    [agents.GitHubBinding(repos=(TARGET_REPO,))] if not _env_token() else []
                ),
            )
        ),
    )
    with _agent_model_key():
        result = await runner.run(
            f"Run this shell script exactly and report its full output:\n```\n{script}\n```"
        )
    return str(result.text or "")


def _repo_url() -> str:
    token = _env_token()
    if token:
        return f"https://x-access-token:{token}@github.com/{TARGET_REPO}.git"
    return f"https://github.com/{TARGET_REPO}.git"


def _clone(branch: str) -> str:
    return (
        "set -e\n"
        f"git clone --depth 50 --branch {branch} "
        f"{_repo_url()} /tmp/r\n"
        "cd /tmp/r\n"
        "git config user.email 'feature-coder@mistral.ai'\n"
        "git config user.name 'feature-coder'\n"
    )


async def read_text(path: str, branch: str = BASE_BRANCH) -> str:
    """Read a repo file: REST via env PAT, else git in a sandbox."""
    import base64

    if _env_token():
        resp = await _rest("GET", f"/repos/{TARGET_REPO}/contents/{path}", params={"ref": branch})
        if resp.status_code >= 400:
            raise RuntimeError(f"GitHub {resp.status_code}: {resp.text[:300]}")
        data = resp.json()
        if data.get("encoding") == "base64":
            return str(base64.b64decode(data["content"]).decode("utf-8"))
        return str(data.get("content", ""))
    script = _clone(branch) + f"cat {path}\n"
    return await _run_git_script(script)


async def write_text(path: str, content: str, branch: str, message: str) -> str:
    """Create/update a file on a branch and push. Idempotent for identical content."""
    import base64

    if _env_token():
        full = f"/repos/{TARGET_REPO}/contents/{path}"
        existing = await _rest("GET", full, params={"ref": branch})
        payload: dict[str, Any] = {
            "message": message,
            "content": base64.b64encode(content.encode()).decode(),
            "branch": branch,
        }
        if existing.status_code == 200:
            cur = str(base64.b64decode(existing.json()["content"]).decode("utf-8"))
            if cur == content:
                return str(existing.json()["sha"])
            payload["sha"] = str(existing.json()["sha"])
        data = await _rest("PUT", full, json=payload)
        if data.status_code >= 400:
            raise RuntimeError(f"GitHub {data.status_code}: {data.text[:300]}")
        return str(data.json()["commit"]["sha"])
    script = (
        _clone(branch)
        + f"git checkout -B {branch} origin/{branch}\n"
        + f"mkdir -p $(dirname {shlex.quote(path)})\n"
        + f"cat > {shlex.quote(path)} <<'GITIO_EOF'\n{content}\nGITIO_EOF\n"
        + "if git diff --quiet; then echo UNCHANGED; else\n"
        + f"git add {shlex.quote(path)} && git commit -m {shlex.quote(message)} "
        + f"&& git push origin {branch}\n"
        + "git rev-parse HEAD\nfi\n"
    )
    out = await _run_git_script(script)
    return out.strip().splitlines()[-1] if out.strip() else ""


async def ensure_branch(base: str, branch: str) -> None:
    """Create branch from base if missing. Idempotent."""
    if branch == base:
        return
    if _env_token():
        resp = await _rest("GET", f"/repos/{TARGET_REPO}/branches/{branch}")
        if resp.status_code == 200:
            return
        ref = await _rest("GET", f"/repos/{TARGET_REPO}/git/ref/heads/{base}")
        await _rest(
            "POST",
            f"/repos/{TARGET_REPO}/git/refs",
            json={"ref": f"refs/heads/{branch}", "sha": ref.json()["object"]["sha"]},
        )
        return
    script = (
        f"git clone --depth 1 --branch {base} {_repo_url()} /tmp/r\n"
        "cd /tmp/r\n"
        f"git ls-remote --exit-code origin refs/heads/{branch} >/dev/null 2>&1 || "
        f"(git checkout -b {branch} && git push origin {branch})\n"
    )
    await _run_git_script(script)


async def fast_forward(target_branch: str, source_branch: str) -> None:
    """Point target_branch at source_branch's head (sequential tickets only)."""
    if _env_token():
        ref = await _rest("GET", f"/repos/{TARGET_REPO}/git/ref/heads/{source_branch}")
        await _rest(
            "PATCH",
            f"/repos/{TARGET_REPO}/git/refs/heads/{target_branch}",
            json={"sha": ref.json()["object"]["sha"], "force": False},
        )
        return
    script = (
        _clone(source_branch)
        + f"git fetch --depth 50 origin {target_branch}\n"
        + f"git push origin HEAD:{target_branch}\n"
    )
    await _run_git_script(script)


async def changed_files(base: str, head: str) -> list[str]:
    if _env_token():
        resp = await _rest("GET", f"/repos/{TARGET_REPO}/compare/{base}...{head}")
        if resp.status_code >= 400:
            raise RuntimeError(f"GitHub {resp.status_code}: {resp.text[:300]}")
        return [str(f["filename"]) for f in resp.json().get("files", [])]
    script = (
        f"git clone {_repo_url()} /tmp/r\n"
        "cd /tmp/r\n"
        f"git fetch --depth 50 origin {base} {head}\n"
        f"git diff --name-only origin/{base}...origin/{head}\n"
    )
    out = await _run_git_script(script)
    return [
        line.strip()
        for line in out.splitlines()
        if line.strip() and not line.startswith(("Run this", "```"))
    ]


async def commit_sha(branch: str) -> str:
    """Head SHA of a branch (the ticket branch is pushed by the coder agent)."""
    if _env_token():
        ref = await _rest("GET", f"/repos/{TARGET_REPO}/git/ref/heads/{branch}")
        if ref.status_code >= 400:
            raise RuntimeError(f"GitHub {ref.status_code}: {ref.text[:300]}")
        return str(ref.json()["object"]["sha"])
    script = f"git ls-remote {_repo_url()} refs/heads/{branch} | cut -f1" + "\n"
    out = await _run_git_script(script)
    return out.strip().splitlines()[-1]


async def check_runs(sha: str) -> CheckStatus:
    """Poll GitHub check-runs for a commit SHA.

    Returns CheckStatus with state pending|green|red|missing and a log
    excerpt (failing run output summary) when red.
    """
    if _env_token():
        resp = await _rest(
            "GET",
            f"/repos/{TARGET_REPO}/commits/{sha}/check-runs",
            params={"per_page": 100},
            headers={"Accept": "application/vnd.github+json"},
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"GitHub {resp.status_code}: {resp.text[:300]}")
        runs = resp.json().get("check_runs", [])
    else:
        script = (
            f"SHA={sha}"
            + "\n"
            + f"gh api --paginate /repos/{TARGET_REPO}/commits/$SHA/check-runs "
            + "--jq '.check_runs[] | [.status, .conclusion, .output.summary] | @tsv'"
            + "\n"
        )
        out = await _run_git_script(script)
        runs = [
            {
                "status": p[0],
                "conclusion": p[1] if len(p) > 1 else None,
                "output": {"summary": p[2] if len(p) > 2 else ""},
            }
            for line in out.splitlines()
            if line.strip() and "	" in line
            for p in [line.split("	")]
        ]
    if not runs:
        return CheckStatus(state="missing")
    if any(r.get("status") != "completed" for r in runs):
        return CheckStatus(state="pending")
    if any(r.get("conclusion") not in ("success", "skipped", "neutral") for r in runs):
        log = next(
            (
                r.get("output", {}).get("summary") or ""
                for r in runs
                if r.get("conclusion") not in ("success", "skipped", "neutral")
            ),
            "",
        )
        return CheckStatus(state="red", log=log[:4000])
    return CheckStatus(state="green")


async def ticket_integrated(spec_branch: str, spec_id: str, ticket_id: str) -> bool:
    """True if the latest ticket branch head is an ancestor of spec_branch.

    Uses the compare API: compare(spec...ticket) is "behind"/"identical" when
    the ticket head is contained in the spec branch (git merge-base semantics).
    """
    if _env_token():
        prefix = f"ticket/{spec_id}-{ticket_id}-a"
        resp = await _rest("GET", f"/repos/{TARGET_REPO}/branches", params={"per_page": 100})
        if resp.status_code >= 400:
            raise RuntimeError(f"GitHub {resp.status_code}: {resp.text[:300]}")
        candidates = [b["name"] for b in resp.json() if b["name"].startswith(prefix)]
        if not candidates:
            return False
        branch = sorted(candidates)[-1]  # highest attempt number
        cmp = await _rest("GET", f"/repos/{TARGET_REPO}/compare/{spec_branch}...{branch}")
        if cmp.status_code >= 400:
            raise RuntimeError(f"GitHub {cmp.status_code}: {cmp.text[:300]}")
        return cmp.json().get("status") in ("behind", "identical")
    # sandbox fallback: git merge-base --is-ancestor
    prefix = f"ticket/{spec_id}-{ticket_id}-a*"
    script = (
        f"git clone --depth 50 {_repo_url()} /tmp/r\n"
        "cd /tmp/r\n"
        f"git fetch --depth 50 origin {spec_branch} "
        f"'refs/heads/{prefix}:refs/remotes/origin/ticket/*'\n"
        f"BR=$(git branch -r --list 'origin/{prefix}' | sort -V | tail -1)\n"
        f'[ -n "$BR" ] && git merge-base --is-ancestor "$BR" origin/{spec_branch}\n'
    )
    out = await _run_git_script(script)
    return out.strip().splitlines()[-1] == "0" if out.strip() else False


def protected_paths_untouched(files: list[str]) -> bool:
    return not any(f == p or f.startswith(p) for f in files for p in PROTECTED_PATHS)


async def open_pr(head: str, base: str, title: str, body: str) -> str:
    """Open a PR head->base, or return the existing open one. Idempotent."""
    if _env_token():
        owner = TARGET_REPO.split("/", 1)[0]
        resp = await _rest(
            "GET",
            f"/repos/{TARGET_REPO}/pulls",
            params={"state": "open", "head": f"{owner}:{head}"},
        )
        if resp.status_code < 400 and resp.json():
            return str(resp.json()[0]["html_url"])
        resp = await _rest(
            "POST",
            f"/repos/{TARGET_REPO}/pulls",
            json={"title": title, "body": body, "head": head, "base": base},
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"GitHub {resp.status_code}: {resp.text[:300]}")
        return str(resp.json()["html_url"])
    script = (
        _clone(base) + f"URL=$(gh pr list --repo {TARGET_REPO} --state open --head {head} "
        "--json url --jq '.[0].url // empty')\n"
        + 'if [ -n "$URL" ]; then echo "$URL"; else\n'
        + f"gh pr create --repo {TARGET_REPO} --head {head} --base {base} "
        + '--title "$TITLE" --body "$BODY" --json url --jq \'.url\'\n'
        + "fi\n"
    )
    env = f"TITLE={shlex.quote(title)} BODY={shlex.quote(body)} "
    out = await _run_git_script(env + script)
    return out.strip().splitlines()[-1] if out.strip() else ""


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
