from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Protocol

from mistralai import agents
from pydantic import JsonValue


@dataclass(frozen=True)
class OperationResult:
    name: str
    ok: bool
    exit_code: int
    stdout: str = ""
    stderr: str = ""


class ProbeSandbox(Protocol):
    async def execute(
        self,
        command: str,
        *,
        cwd: str | None = None,
        timeout_seconds: int | None = None,
        env: Mapping[str, str] | None = None,
    ) -> agents.SandboxExecutionResult: ...


async def run_filesystem_probe(sandbox: ProbeSandbox) -> list[OperationResult]:
    from mistralai.vibe.harness.runtime.sandbox import (
        build_helper_command,
        build_helper_install_command,
        build_helper_run_command,
    )

    results: list[OperationResult] = []

    async def run(name: str, command: str, timeout_seconds: int = 30) -> None:
        try:
            result = await sandbox.execute(
                command,
                cwd="/workspace",
                timeout_seconds=timeout_seconds,
            )
            results.append(
                OperationResult(
                    name=name,
                    ok=result.exit_code == 0,
                    exit_code=result.exit_code,
                    stdout=result.stdout[-2000:],
                    stderr=result.stderr[-2000:],
                )
            )
        except Exception as error:
            results.append(
                OperationResult(
                    name=name,
                    ok=False,
                    exit_code=-1,
                    stderr=f"{type(error).__name__}: {error}"[-2000:],
                )
            )

    run_command = build_helper_run_command()

    def tool_command(operation: str, payload: dict[str, JsonValue]) -> str:
        return build_helper_command(run_command, operation, payload)

    await run("python", "python3 --version")
    await run("install", build_helper_install_command(), timeout_seconds=120)
    await run(
        "write",
        tool_command(
            "write_file",
            {
                "workspace": "/workspace",
                "sandbox": True,
                "path": "filesystem-probe.txt",
                "content": "filesystem probe\n",
            },
        ),
    )
    await run(
        "read",
        tool_command(
            "read_file",
            {
                "workspace": "/workspace",
                "sandbox": True,
                "path": "filesystem-probe.txt",
            },
        ),
    )
    await run(
        "list",
        tool_command(
            "bash",
            {
                "workspace": "/workspace",
                "sandbox": True,
                "command": "ls -la /workspace",
                "timeout_seconds": 30,
            },
        ),
    )
    await run(
        "delete",
        tool_command(
            "bash",
            {
                "workspace": "/workspace",
                "sandbox": True,
                "command": "rm /workspace/filesystem-probe.txt",
                "timeout_seconds": 30,
            },
        ),
    )
    await run("verify_delete", "test ! -e /workspace/filesystem-probe.txt")
    return results


class FilesystemProbeHook(agents.SandboxHook):
    def __init__(self, probe_id: str) -> None:
        super().__init__()
        self.probe_id = probe_id

    async def on_create(self, ctx: agents.SandboxCallbackContext) -> None:
        results = await run_filesystem_probe(ctx.sandbox)
        report = {
            "probe_id": self.probe_id,
            "operations": [asdict(result) for result in results],
        }
        print(f"FILESYSTEM_PROBE_REPORT={json.dumps(report, separators=(',', ':'))}", flush=True)
        failed = [result.name for result in results if not result.ok]
        if failed:
            raise RuntimeError(f"filesystem probe {self.probe_id} failed: {', '.join(failed)}")
