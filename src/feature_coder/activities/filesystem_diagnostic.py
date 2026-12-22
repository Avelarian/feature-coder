from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from time import monotonic

import mistralai.workflows as workflows


@dataclass
class FilesystemProbeResult:
    image: str
    ok: bool
    session_id: str = ""
    duration_seconds: float = 0.0
    error_type: str = ""
    error_message: str = ""


@workflows.activity(
    start_to_close_timeout=timedelta(minutes=25),
    retry_policy_max_attempts=1,
)
async def probe_filesystem(probe_id: str) -> list[FilesystemProbeResult]:
    from mistralai import agents

    from ..agent import (
        CODER_MODEL,
        DEFAULT_BACKEND_SANDBOX_IMAGE,
        DEFAULT_FRONTEND_SANDBOX_IMAGE,
        SANDBOX_PYTHON_SETUP,
        SANDBOX_SETUP_TIMEOUT_SECONDS,
    )
    from ..filesystem_probe import FilesystemProbeHook
    from ..gitio import _agent_model_key

    projects = (
        ("backend", "rust:1-bookworm", DEFAULT_BACKEND_SANDBOX_IMAGE),
        ("frontend", "node:22-bookworm", DEFAULT_FRONTEND_SANDBOX_IMAGE),
    )
    results: list[FilesystemProbeResult] = []
    for key, image_label, image in projects:
        probe_key = f"{probe_id}-{key}"
        sandbox = agents.MistralSandbox(
            image=image,
            network=agents.Network.all(),
            setup_script=SANDBOX_PYTHON_SETUP,
            setup_script_timeout_seconds=SANDBOX_SETUP_TIMEOUT_SECONDS,
            header_bindings=(),
            hooks=(FilesystemProbeHook(probe_key),),
            ttl_seconds=600,
        )
        agent = agents.Agent(
            model=CODER_MODEL,
            name=f"feature-coder-filesystem-diagnostic-{key}",
            environment=sandbox,
        )
        session_id = ""
        started = monotonic()
        try:
            with _agent_model_key():
                session = await agent.start_session(
                    idempotency_key=f"filesystem-diagnostic-{probe_key}"
                )
                session_id = session.id
                await session.cancel()
        except Exception as error:
            results.append(
                FilesystemProbeResult(
                    image=image_label,
                    ok=False,
                    session_id=session_id,
                    duration_seconds=monotonic() - started,
                    error_type=type(error).__name__,
                    error_message=str(error)[:2000],
                )
            )
        else:
            results.append(
                FilesystemProbeResult(
                    image=image_label,
                    ok=True,
                    session_id=session_id,
                    duration_seconds=monotonic() - started,
                )
            )
    return results
