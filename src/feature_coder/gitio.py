"""All side effects of the chain live here: GitHub I/O and sandbox runs.

GitHub access: fine-grained PAT in env GITHUB_TOKEN, scoped to the target repo
(contents + pull requests only). Sandbox runs use mistralai-agents with a
MistralSandbox; the sandbox clones the target repo on the ticket branch.
"""

from __future__ import annotations

import os
import re
from typing import Any

from github import Github
from github.GithubException import GithubException
from pydantic import BaseModel

from .models import AgentRunResult, ChecksResult, Spec, Ticket

TARGET_REPO = os.environ.get("FAMBANK_REPO", "Avelarian/fambank")
BASE_BRANCH = os.environ.get("FAMBANK_BASE_BRANCH", "main")
CODER_MODEL = os.environ.get("CODER_MODEL", "mistral-large-4-0")
PRICE_EUR_PER_1M_TOKENS = float(os.environ.get("CODER_PRICE_EUR_PER_1M_TOKENS", "3.0"))
SANDBOX_IMAGE = os.environ.get("CODER_SANDBOX_IMAGE", "")

PROTECTED_PATHS: tuple[str, ...] = (
    "AGENTS.md",
    "GLOSSARY.md",
    "docs/adr/",
    ".agents/",
    ".github/workflows/",
    ".gitlab-ci.yml",
    ".circleci/",
)


def _github() -> Github:
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        raise RuntimeError("GITHUB_TOKEN is not set")
    return Github(token)


def _repo() -> Any:
    return _github().get_repo(TARGET_REPO)  # PyGithub is untyped


def read_text(path: str, branch: str = BASE_BRANCH) -> str:
    repo = _repo()
    return str(repo.get_contents(path, ref=branch).decoded_content.decode("utf-8"))


def write_text(path: str, content: str, branch: str, message: str) -> str:
    """Create or update a file on a branch. Idempotent for identical content."""
    repo = _repo()
    try:
        existing = repo.get_contents(path, ref=branch)
        if existing.decoded_content.decode("utf-8") == content:
            return str(existing.sha)
        result = repo.update_file(path, message, content, existing.sha, branch=branch)
        return str(result["commit"].sha)
    except GithubException as exc:
        if exc.status != 404:
            raise
        result = repo.create_file(path, message, content, branch=branch)
        return str(result["commit"].sha)


def ensure_branch(base: str, branch: str) -> None:
    """Create branch from base if missing. Idempotent."""
    repo = _repo()
    if branch == base:
        return
    try:
        repo.get_branch(branch)
        return
    except GithubException as exc:
        if exc.status != 404:
            raise
    base_ref = repo.get_git_ref(f"heads/{base}")
    repo.create_git_ref(f"refs/heads/{branch}", base_ref.object.sha)


def fast_forward(target_branch: str, source_branch: str) -> None:
    """Point target_branch at source_branch's head (sequential tickets only)."""
    repo = _repo()
    sha = repo.get_git_ref(f"heads/{source_branch}").object.sha
    repo.get_git_ref(f"heads/{target_branch}").edit(sha, force=False)


def changed_files(base: str, head: str) -> list[str]:
    repo = _repo()
    comparison = repo.compare(base, head)
    return [f.filename for f in comparison.files]


def protected_paths_untouched(files: list[str]) -> bool:
    return not any(f == p or f.startswith(p) for f in files for p in PROTECTED_PATHS)


def open_pr(head: str, base: str, title: str, body: str) -> str:
    """Open a PR head->base, or return the existing open one. Idempotent."""
    repo = _repo()
    owner = TARGET_REPO.split("/", 1)[0]
    existing = repo.get_pulls(state="open", head=f"{owner}:{head}")
    for pr in existing:
        return str(pr.html_url)
    pr = repo.create_pull(title=title, body=body, head=head, base=base)
    return str(pr.html_url)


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
    token = os.environ.get("GITHUB_TOKEN", "")
    repo_url = f"https://x-access-token:{token}@github.com/{TARGET_REPO}.git"
    return (
        "set -e\n"
        f"git clone --depth 1 --branch {branch} {repo_url} /workspace/fambank\n"
        "cd /workspace/fambank\n"
        "git config user.name 'feature-coder'\n"
        "git config user.email 'feature-coder@mistral.ai'\n"
    )


def _parse_json_block(text: str, model_cls: type[BaseModel]) -> BaseModel:
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        raise ValueError(f"agent output has no JSON block: {text[:400]}")
    return model_cls.model_validate_json(match.group(0))


def run_agent_in_sandbox(
    spec: Spec, ticket: Ticket, branch: str, attempt: int, fix_report: str
) -> AgentRunResult:
    """Run the coder agent in a fresh MistralSandbox seeded with the branch.

    Returns commit SHA, report, questions.md content and cost estimate.
    """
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

    import asyncio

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
    from pydantic import BaseModel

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

    import asyncio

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
- Never push to the default branch. Commit on {branch} only.
- If the ticket is ambiguous, write your questions to specs/{spec.spec_id}/questions.md.
{fix_section}
When done, commit everything on {branch} and answer with the CoderOutput JSON:
commit_sha = full HEAD commit SHA, report = what you did and test results,
questions = content of questions.md if you wrote one, else "".
"""
