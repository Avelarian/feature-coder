from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from time import monotonic

import mistralai.workflows as workflows

from ..constants import TARGET_REPO


@dataclass
class SandboxProbeResult:
    project: str
    ok: bool
    session_id: str = ""
    duration_seconds: float = 0.0
    error_type: str = ""
    error_message: str = ""


def _setup_script(project: str) -> str:
    if project == "backend":
        project_setup = (
            "rustup component add rustfmt clippy\n"
            "rustc --version\n"
            "cargo --version\n"
            "rustfmt --version\n"
            "cargo clippy --version\n"
        )
    elif project == "frontend":
        project_setup = "node --version\nnpm --version\n"
    else:
        raise ValueError(f"unknown sandbox project: {project}")

    return (
        "set -eux\n"
        "export GIT_TERMINAL_PROMPT=0\n"
        f"{project_setup}"
        "git --version\n"
        "curl --version\n"
        f"git ls-remote https://github.com/{TARGET_REPO}.git HEAD\n"
        "curl -fsSL --max-time 30 -A feature-coder-diagnostic -o /dev/null "
        "https://crates.io/api/v1/crates/serde\n"
        "curl -fsSL --max-time 30 -A feature-coder-diagnostic -o /dev/null "
        "https://registry.npmjs.org/react/latest\n"
    )


@workflows.activity(
    start_to_close_timeout=timedelta(minutes=15),
    retry_policy_max_attempts=1,
)
async def probe_sandbox(probe_id: str) -> list[SandboxProbeResult]:
    from mistralai import agents

    from ..agent import (
        CODER_MODEL,
        DEFAULT_BACKEND_SANDBOX_IMAGE,
        DEFAULT_FRONTEND_SANDBOX_IMAGE,
    )
    from ..gitio import _agent_model_key

    projects = (
        ("backend", DEFAULT_BACKEND_SANDBOX_IMAGE),
        ("frontend", DEFAULT_FRONTEND_SANDBOX_IMAGE),
    )
    results: list[SandboxProbeResult] = []
    for project, image in projects:
        sandbox = agents.MistralSandbox(
            image=image,
            network=agents.Network.all(),
            header_bindings=(),
            setup_script=_setup_script(project),
            ttl_seconds=600,
        )
        agent = agents.Agent(
            model=CODER_MODEL,
            name=f"feature-coder-sandbox-diagnostic-{project}",
            environment=sandbox,
        )
        session_id = ""
        started = monotonic()
        try:
            with _agent_model_key():
                session = await agent.start_session(
                    idempotency_key=f"sandbox-diagnostic-b-{probe_id}-{project}"
                )
                session_id = session.id
                await session.cancel()
        except Exception as error:
            results.append(
                SandboxProbeResult(
                    project=project,
                    ok=False,
                    session_id=session_id,
                    duration_seconds=monotonic() - started,
                    error_type=type(error).__name__,
                    error_message=str(error)[:500],
                )
            )
        else:
            results.append(
                SandboxProbeResult(
                    project=project,
                    ok=True,
                    session_id=session_id,
                    duration_seconds=monotonic() - started,
                )
            )
    return results
