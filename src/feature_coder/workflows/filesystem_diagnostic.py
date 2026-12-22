from __future__ import annotations

from datetime import timedelta

import mistralai.workflows as workflows

from ..activities.filesystem_diagnostic import FilesystemProbeResult, probe_filesystem


@workflows.workflow.define(
    name="filesystem_diagnostic",
    execution_timeout=timedelta(minutes=30),
)
class FilesystemDiagnosticWorkflow:
    @workflows.workflow.entrypoint
    async def run(self, probe_id: str) -> list[FilesystemProbeResult]:
        return await probe_filesystem(probe_id)
