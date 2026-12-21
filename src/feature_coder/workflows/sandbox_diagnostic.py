from __future__ import annotations

from datetime import timedelta

import mistralai.workflows as workflows

from ..activities.sandbox_diagnostic import SandboxProbeResult, probe_sandbox


@workflows.workflow.define(
    name="sandbox_diagnostic",
    execution_timeout=timedelta(minutes=20),
)
class SandboxDiagnosticWorkflow:
    @workflows.workflow.entrypoint
    async def run(self, probe_id: str) -> list[SandboxProbeResult]:
        return await probe_sandbox(probe_id)
