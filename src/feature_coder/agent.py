"""Coder agent definition (mistralai-agents)."""

from __future__ import annotations

import os

from mistralai import agents

CODER_MODEL = os.environ.get("CODER_MODEL", "mistral-large-4-0")
CODER_MAX_TURNS = int(os.environ.get("CODER_MAX_TURNS", "60"))
SANDBOX_IMAGE = os.environ.get("CODER_SANDBOX_IMAGE", "")
TARGET_REPO = os.environ.get("FAMBANK_REPO", "Avelarian/fambank")

BASE_INSTRUCTIONS = """You are the coder agent of the feature-coder chain.
You work in a throwaway MistralSandbox with a fresh clone of the target repo.
Implement exactly one ticket, test-driven, inside its declared scope.
Commit and push on the ticket branch only. Never touch protected paths or the
default branch. End your turn with the required JSON output (commit_sha, report,
questions).
"""

FIX_MODE_INSTRUCTIONS = """
A previous attempt failed the slice checks (cargo fmt/clippy/test or protected
paths). Read the failure report in the prompt, fix the root cause with a failing
test first, and commit and push the fix on the same branch.
"""


def build_coder_agent(
    fix_mode: bool = False, setup_script: str = "", push_repo: bool = False
) -> agents.Agent:
    instructions = BASE_INSTRUCTIONS + (FIX_MODE_INSTRUCTIONS if fix_mode else "")
    import os as _os

    # Prefer the env PAT embedded in the clone URL; GitHubBinding needs Sandbox
    # Proxy, which is unavailable in some deployments.
    header_bindings = (
        [agents.GitHubBinding(repos=(TARGET_REPO,))]
        if push_repo and not (_os.environ.get("GITHUB_TOKEN") or _os.environ.get("GH_TOKEN"))
        else []
    )
    if SANDBOX_IMAGE:
        sandbox = agents.MistralSandbox(
            image=SANDBOX_IMAGE,
            network=agents.Network.all(),
            setup_script=setup_script,
            header_bindings=header_bindings,
        )
    else:
        sandbox = agents.MistralSandbox(
            network=agents.Network.all(),
            setup_script=setup_script,
            header_bindings=header_bindings,
        )
    return agents.Agent(
        model=CODER_MODEL,
        name="feature-coder-ticket",
        instructions=instructions,
        max_iterations=CODER_MAX_TURNS,
        environment=sandbox,
    )
