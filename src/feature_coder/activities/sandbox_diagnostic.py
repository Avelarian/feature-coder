from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

import mistralai.workflows as workflows


@dataclass
class SandboxProbeResult:
    ok: bool
    session_id: str = ""
    error_type: str = ""
    error_message: str = ""


@workflows.activity(
    start_to_close_timeout=timedelta(minutes=5),
    retry_policy_max_attempts=1,
)
async def probe_sandbox(probe_id: str) -> SandboxProbeResult:
    from mistralai import agents

    from ..agent import CODER_MODEL
    from ..gitio import _agent_model_key

    sandbox = agents.MistralSandbox(
        network=agents.Network.none(),
        header_bindings=(),
        setup_script="pwd",
        ttl_seconds=600,
    )
    agent = agents.Agent(
        model=CODER_MODEL,
        name="feature-coder-sandbox-diagnostic",
        environment=sandbox,
    )
    try:
        with _agent_model_key():
            session = await agent.start_session(idempotency_key=f"sandbox-diagnostic-{probe_id}")
            await session.cancel()
    except Exception as error:
        return SandboxProbeResult(
            ok=False,
            error_type=type(error).__name__,
            error_message=str(error)[:500],
        )
    return SandboxProbeResult(ok=True, session_id=session.id)
