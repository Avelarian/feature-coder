"""Worker entrypoint: registers the workflow and runs it against Mistral Cloud."""

from __future__ import annotations

import asyncio

import mistralai.workflows as workflows

from .workflows.feature_coder import FeatureCoderWorkflow
from .workflows.sandbox_diagnostic import SandboxDiagnosticWorkflow


async def main() -> None:
    await workflows.run_worker([FeatureCoderWorkflow, SandboxDiagnosticWorkflow])


if __name__ == "__main__":
    asyncio.run(main())
