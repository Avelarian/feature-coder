"""Coder agent definition (mistralai-agents)."""

from __future__ import annotations

import os
from collections.abc import Callable

from mistralai import agents
from pydantic import BaseModel

from .agent_hooks import (
    BudgetTracker,
    SessionTracker,
    SessionTrackerHook,
    ToolCallTracker,
    ToolLoggingHook,
    UsageMeterHook,
    make_structured_output_hook,
)
from .costing import UsageSnapshot, price_for_model
from .models import project_for_ticket as project_for_ticket
from .sandbox_diff import SandboxDiffExtractor, SandboxDiffExtractorHook
from .truncation import ToolResultTruncationHook
from .zone_guardrail import ZoneGuardrail

CODER_MODEL = os.environ.get("CODER_MODEL", "mistral-large-4-0")
CODER_MAX_TURNS = int(os.environ.get("CODER_MAX_TURNS", "40"))
DEFAULT_BACKEND_SANDBOX_IMAGE = "docker.io/library/rust:1-bookworm"
DEFAULT_FRONTEND_SANDBOX_IMAGE = "docker.io/library/node:22-bookworm"
SANDBOX_SETUP_TIMEOUT_SECONDS = 900
SANDBOX_PYTHON_SETUP = (
    "set -e\n"
    "if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)'; then\n"
    "  export UV_PYTHON_INSTALL_MIRROR=https://github.com/astral-sh/"
    "python-build-standalone/releases/download\n"
    "  curl -fsSL https://github.com/astral-sh/uv/releases/download/0.13.13/"
    "uv-installer.sh -o /tmp/uv-installer.sh\n"
    "  (\n"
    "    export XDG_BIN_HOME=/usr/local/bin\n"
    "    export UV_NO_MODIFY_PATH=1\n"
    "    export UV_DISABLE_UPDATE=1\n"
    "    export INSTALLER_DOWNLOAD_URL=https://github.com/astral-sh/uv/releases/download/0.13.13\n"
    "    sh /tmp/uv-installer.sh\n"
    "  )\n"
    "  uv python install 3.12.16 --no-config\n"
    '  ln -sf "$(uv python find 3.12.16)" /usr/local/bin/python3\n'
    "fi\n"
)

BASE_INSTRUCTIONS = """You are the coder agent of the feature-coder chain.
You work in a throwaway MistralSandbox with a fresh public clone of the target repo.
Implement exactly one ticket, test-driven, inside its declared zone.
Do not commit or push. Never touch protected paths or the default branch.
Edit files in place using your file tools. Do not paste file contents in your answer;
the worker reads changes directly from the sandbox. Return a report, spec questions,
and infrastructure errors in the required JSON output.

Repo conventions:
- Module registration: new modules must be registered in the parent mod.rs file.
- Migrations live in backend/migrations/ (NOT behind src/).
- Test adapters: backend/src/adapters/memory.rs provides in-memory implementations for tests.
- Files outside your zone are blocked at write time — you will get a "path denied" error.
- If you need to edit a file outside your ticket's scope but inside the zone, go ahead;
  it will be reported as scope drift, not blocked.

Be economical with tool calls; every result stays in your context:
- Use grep/head/tail to inspect large files instead of reading them whole.
- Prefer the repo's fc-check wrapper (when mentioned in your task) over raw
  build/test commands; it prints a short summary and saves full logs to a file.
- Do not re-read files you already read this session.
- Do not paste file contents into your answers.
- Use pure ASCII in all file content: no em dashes, no ellipsis character,
  no currency symbols (write "..." and "EUR", not the typographic forms).
"""

FIX_MODE_INSTRUCTIONS = """
A previous attempt failed the slice checks (cargo fmt/clippy/test or protected
paths). Read the failure report in the prompt, fix the root cause with a failing
test first, and edit the files in place.
"""


def _image_for_project(project: str) -> str:
    if project == "backend":
        return os.environ.get("CODER_BACKEND_SANDBOX_IMAGE") or DEFAULT_BACKEND_SANDBOX_IMAGE
    if project == "frontend":
        return os.environ.get("CODER_FRONTEND_SANDBOX_IMAGE") or DEFAULT_FRONTEND_SANDBOX_IMAGE
    raise ValueError(f"unknown sandbox project: {project}")


def _ignore_usage(snapshot: UsageSnapshot) -> None:
    del snapshot


def build_coder_agent(
    fix_mode: bool = False,
    setup_script: str = "",
    project: str = "backend",
    usage_reporter: Callable[[UsageSnapshot], None] | None = None,
    session_tracker: SessionTracker | None = None,
    diff_extractor: SandboxDiffExtractor | None = None,
    output_model: type[BaseModel] | None = None,
    zone_patterns: tuple[str, ...] = (),
    deny_patterns: tuple[str, ...] = (),
    budget_eur: float | None = None,
    budget_tracker: BudgetTracker | None = None,
) -> agents.Agent:
    price_for_model(CODER_MODEL)
    tracker = session_tracker or SessionTracker()
    instructions = BASE_INSTRUCTIONS + (FIX_MODE_INSTRUCTIONS if fix_mode else "")
    sandbox = agents.MistralSandbox(
        image=_image_for_project(project),
        network=agents.Network.all(),
        setup_script=SANDBOX_PYTHON_SETUP + setup_script,
        setup_script_timeout_seconds=SANDBOX_SETUP_TIMEOUT_SECONDS,
        header_bindings=(),
    )
    hooks: list[agents.Hook] = [
        UsageMeterHook(
            model=CODER_MODEL,
            reporter=usage_reporter or _ignore_usage,
            budget_eur=budget_eur,
            budget_tracker=budget_tracker,
        ),
        SessionTrackerHook(tracker),
        ToolLoggingHook(ToolCallTracker()),
        ToolResultTruncationHook(),
    ]
    if diff_extractor is not None:
        hooks.append(SandboxDiffExtractorHook(diff_extractor))
    if output_model is not None:
        hooks.append(make_structured_output_hook(output_model))
    guardrails: list[agents.Hook] = []
    if zone_patterns or deny_patterns:
        guardrails.append(
            ZoneGuardrail(
                zone_patterns=zone_patterns,
                deny_patterns=deny_patterns,
            )
        )
    return agents.Agent(
        model=CODER_MODEL,
        name="feature-coder-ticket",
        instructions=instructions,
        max_iterations=CODER_MAX_TURNS,
        environment=sandbox,
        hooks=hooks,
        guardrails=guardrails,
    )
