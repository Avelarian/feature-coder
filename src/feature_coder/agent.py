"""Coder agent definition (mistralai-agents)."""

from __future__ import annotations

import os

from mistralai import agents

from .models import Ticket

CODER_MODEL = os.environ.get("CODER_MODEL", "mistral-large-4-0")
CODER_MAX_TURNS = int(os.environ.get("CODER_MAX_TURNS", "60"))
DEFAULT_BACKEND_SANDBOX_IMAGE = "docker.io/library/rust:1-bookworm"
DEFAULT_FRONTEND_SANDBOX_IMAGE = "docker.io/library/node:22-bookworm"

BASE_INSTRUCTIONS = """You are the coder agent of the feature-coder chain.
You work in a throwaway MistralSandbox with a fresh public clone of the target repo.
Implement exactly one ticket, test-driven, inside its declared scope.
Do not commit or push. Never touch protected paths or the default branch.
Return complete file changes, a report, spec questions, and infrastructure errors in the
required JSON output.
"""

FIX_MODE_INSTRUCTIONS = """
A previous attempt failed the slice checks (cargo fmt/clippy/test or protected
paths). Read the failure report in the prompt, fix the root cause with a failing
test first, and return the complete updated file changes.
"""


def project_for_ticket(ticket: Ticket) -> str:
    if ticket.checks is not None and "frontend" in ticket.checks:
        return "frontend"
    return "backend"


def _image_for_project(project: str) -> str:
    if project == "backend":
        return os.environ.get("CODER_BACKEND_SANDBOX_IMAGE") or DEFAULT_BACKEND_SANDBOX_IMAGE
    if project == "frontend":
        return os.environ.get("CODER_FRONTEND_SANDBOX_IMAGE") or DEFAULT_FRONTEND_SANDBOX_IMAGE
    raise ValueError(f"unknown sandbox project: {project}")


def build_coder_agent(
    fix_mode: bool = False,
    setup_script: str = "",
    project: str = "backend",
) -> agents.Agent:
    instructions = BASE_INSTRUCTIONS + (FIX_MODE_INSTRUCTIONS if fix_mode else "")
    sandbox = agents.MistralSandbox(
        image=_image_for_project(project),
        network=agents.Network.all(),
        setup_script=setup_script,
        header_bindings=(),
    )
    return agents.Agent(
        model=CODER_MODEL,
        name="feature-coder-ticket",
        instructions=instructions,
        max_iterations=CODER_MAX_TURNS,
        environment=sandbox,
    )
