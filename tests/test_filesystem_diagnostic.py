import base64
import json
import unittest
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

import temporalio.activity
from mistralai import agents
from mistralai.workflows import prepare_workflows
from mistralai.workflows.core.sandbox import get_sandbox_restrictions
from mistralai.workflows.testing.test_worker import get_internal_activities
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker
from temporalio.worker.workflow_sandbox import SandboxedWorkflowRunner

from feature_coder.activities.filesystem_diagnostic import (
    FilesystemProbeResult,
    probe_filesystem,
)
from feature_coder.agent import (
    DEFAULT_BACKEND_SANDBOX_IMAGE,
    DEFAULT_FRONTEND_SANDBOX_IMAGE,
    SANDBOX_PYTHON_SETUP,
    SANDBOX_SETUP_TIMEOUT_SECONDS,
)
from feature_coder.filesystem_probe import (
    FilesystemProbeHook,
    OperationResult,
    run_filesystem_probe,
)
from feature_coder.workflows.filesystem_diagnostic import FilesystemDiagnosticWorkflow

OPERATIONS = ["python", "install", "write", "read", "list", "delete", "verify_delete"]


class FakeSandbox:
    def __init__(
        self,
        failures: set[str] | None = None,
        errors: dict[str, Exception] | None = None,
    ) -> None:
        self.failures = failures or set()
        self.errors = errors or {}
        self.calls: list[tuple[str, str, str | None, int | None]] = []

    async def execute(
        self,
        command: str,
        *,
        cwd: str | None = None,
        timeout_seconds: int | None = None,
        env: Any = None,
    ) -> agents.SandboxExecutionResult:
        del env
        name = OPERATIONS[len(self.calls)]
        self.calls.append((name, command, cwd, timeout_seconds))
        if name in self.errors:
            raise self.errors[name]
        exit_code = 1 if name in self.failures else 0
        return agents.SandboxExecutionResult(
            exit_code=exit_code,
            stdout=f"{name} stdout",
            stderr=f"{name} stderr",
        )


def make_agent(session_id: str, error: Exception | None = None) -> tuple[MagicMock, MagicMock]:
    session = MagicMock()
    session.id = session_id
    session.cancel = AsyncMock()
    agent = MagicMock()
    if error is None:
        agent.start_session = AsyncMock(return_value=session)
    else:
        agent.start_session = AsyncMock(side_effect=error)
    agent.run = MagicMock()
    return agent, session


def request_payload(command: str) -> dict[str, Any]:
    encoded = command.rsplit(" ", 1)[-1]
    return cast(dict[str, Any], json.loads(base64.urlsafe_b64decode(encoded)))


class TestFilesystemProbe(unittest.IsolatedAsyncioTestCase):
    async def test_direct_probe_uses_real_helper_operations_in_workspace(self) -> None:
        sandbox = FakeSandbox()

        results = await run_filesystem_probe(sandbox)

        self.assertEqual([result.name for result in results], OPERATIONS)
        self.assertTrue(all(result.ok for result in results))
        self.assertEqual([call[0] for call in sandbox.calls], OPERATIONS)
        self.assertTrue(all(call[2] == "/workspace" for call in sandbox.calls))
        self.assertEqual(sandbox.calls[1][3], 120)
        self.assertTrue(
            all(call[3] == 30 for index, call in enumerate(sandbox.calls) if index != 1)
        )

        write = request_payload(sandbox.calls[2][1])
        self.assertEqual(
            write,
            {
                "workspace": "/workspace",
                "sandbox": True,
                "path": "filesystem-probe.txt",
                "content": "filesystem probe\n",
            },
        )
        read = request_payload(sandbox.calls[3][1])
        self.assertEqual(read["path"], "filesystem-probe.txt")
        self.assertEqual(read["workspace"], "/workspace")
        self.assertTrue(read["sandbox"])
        list_request = request_payload(sandbox.calls[4][1])
        self.assertEqual(list_request["command"], "ls -la /workspace")
        delete = request_payload(sandbox.calls[5][1])
        self.assertEqual(delete["command"], "rm /workspace/filesystem-probe.txt")
        self.assertIn("test ! -e /workspace/filesystem-probe.txt", sandbox.calls[6][1])

    async def test_direct_probe_records_errors_and_finishes_all_operations(self) -> None:
        sandbox = FakeSandbox(
            failures={"write", "list"},
            errors={"read": RuntimeError("read boom")},
        )

        results = await run_filesystem_probe(sandbox)

        self.assertEqual([result.name for result in results], OPERATIONS)
        self.assertFalse(results[2].ok)
        self.assertFalse(results[3].ok)
        self.assertEqual(results[3].exit_code, -1)
        self.assertIn("read boom", results[3].stderr)
        self.assertFalse(results[4].ok)
        self.assertTrue(results[5].ok)
        self.assertTrue(results[6].ok)

    async def test_hook_prints_report_and_raises_after_failures(self) -> None:
        operations = [
            OperationResult(name="python", ok=True, exit_code=0),
            OperationResult(
                name="write",
                ok=False,
                exit_code=1,
                stderr="invalid syntax",
            ),
        ]
        hook = FilesystemProbeHook("probe-1")
        ctx = cast(agents.SandboxCallbackContext, SimpleNamespace(sandbox=MagicMock()))

        with (
            patch(
                "feature_coder.filesystem_probe.run_filesystem_probe",
                new=AsyncMock(return_value=operations),
            ),
            patch("builtins.print") as print_mock,
        ):
            with self.assertRaisesRegex(RuntimeError, "write"):
                await hook.on_create(ctx)

        prefix = "FILESYSTEM_PROBE_REPORT="
        printed = print_mock.call_args.args[0]
        self.assertTrue(printed.startswith(prefix))
        report = json.loads(printed.removeprefix(prefix))
        self.assertEqual(report["probe_id"], "probe-1")
        self.assertEqual(report["operations"][1]["stderr"], "invalid syntax")

    async def test_hook_does_not_raise_when_all_operations_pass(self) -> None:
        operations = [OperationResult(name="python", ok=True, exit_code=0)]
        hook = FilesystemProbeHook("probe-2")
        ctx = cast(agents.SandboxCallbackContext, SimpleNamespace(sandbox=MagicMock()))

        with (
            patch(
                "feature_coder.filesystem_probe.run_filesystem_probe",
                new=AsyncMock(return_value=operations),
            ),
            patch("builtins.print"),
        ):
            await hook.on_create(ctx)


class TestFilesystemDiagnosticActivity(unittest.IsolatedAsyncioTestCase):
    async def test_activity_probes_backend_then_frontend_without_model_run(self) -> None:
        backend, backend_session = make_agent("backend-session")
        frontend, frontend_session = make_agent("frontend-session")
        sandboxes = [MagicMock(), MagicMock()]

        with (
            patch("mistralai.agents.MistralSandbox", side_effect=sandboxes) as sandbox_class,
            patch("mistralai.agents.Agent", side_effect=[backend, frontend]) as agent_class,
            patch("feature_coder.gitio._agent_model_key"),
        ):
            results = await probe_filesystem("probe-1")

        self.assertEqual(
            [result.image for result in results],
            ["rust:1-bookworm", "node:22-bookworm"],
        )
        self.assertTrue(all(result.ok for result in results))
        self.assertEqual(
            [result.session_id for result in results],
            ["backend-session", "frontend-session"],
        )
        backend_session.cancel.assert_awaited_once_with()
        frontend_session.cancel.assert_awaited_once_with()
        backend.run.assert_not_called()
        frontend.run.assert_not_called()

        expected_images = [DEFAULT_BACKEND_SANDBOX_IMAGE, DEFAULT_FRONTEND_SANDBOX_IMAGE]
        for index, label in enumerate(("backend", "frontend")):
            kwargs = sandbox_class.call_args_list[index].kwargs
            self.assertEqual(kwargs["image"], expected_images[index])
            self.assertEqual(kwargs["network"], agents.Network.all())
            self.assertEqual(kwargs["setup_script"], SANDBOX_PYTHON_SETUP)
            self.assertEqual(
                kwargs["setup_script_timeout_seconds"],
                SANDBOX_SETUP_TIMEOUT_SECONDS,
            )
            self.assertEqual(kwargs["header_bindings"], ())
            self.assertEqual(kwargs["ttl_seconds"], 600)
            self.assertNotIn("fambank", kwargs["setup_script"])
            self.assertIsInstance(kwargs["hooks"][0], FilesystemProbeHook)
            self.assertEqual(
                kwargs["hooks"][0].probe_id,
                f"probe-1-{label}",
            )
            self.assertIs(agent_class.call_args_list[index].kwargs["environment"], sandboxes[index])

        self.assertEqual(
            backend.start_session.await_args.kwargs["idempotency_key"],
            "filesystem-diagnostic-probe-1-backend",
        )
        self.assertEqual(
            frontend.start_session.await_args.kwargs["idempotency_key"],
            "filesystem-diagnostic-probe-1-frontend",
        )

    async def test_activity_reports_backend_error_and_still_probes_frontend(self) -> None:
        backend, backend_session = make_agent("unused", RuntimeError("invalid syntax"))
        frontend, frontend_session = make_agent("frontend-session")

        with (
            patch("mistralai.agents.MistralSandbox"),
            patch("mistralai.agents.Agent", side_effect=[backend, frontend]),
            patch("feature_coder.gitio._agent_model_key"),
        ):
            results = await probe_filesystem("probe-2")

        self.assertFalse(results[0].ok)
        self.assertEqual(results[0].error_type, "RuntimeError")
        self.assertEqual(results[0].error_message, "invalid syntax")
        self.assertTrue(results[1].ok)
        backend_session.cancel.assert_not_awaited()
        frontend_session.cancel.assert_awaited_once_with()

    async def test_workflow_delegates_to_activity(self) -> None:
        expected = [
            FilesystemProbeResult(image="rust:1-bookworm", ok=False),
            FilesystemProbeResult(
                image="node:22-bookworm",
                ok=True,
                session_id="frontend-session",
            ),
        ]

        @temporalio.activity.defn(name="probe_filesystem")
        async def fake_probe(probe_id: str) -> list[FilesystemProbeResult]:
            self.assertEqual(probe_id, "probe-1")
            return expected

        environment = await WorkflowEnvironment.start_time_skipping()
        try:
            with prepare_workflows([FilesystemDiagnosticWorkflow]) as prepared:
                workflow_class: Any = prepared[0]
                async with Worker(
                    environment.client,
                    task_queue="feature-coder-test",
                    workflows=prepared,
                    activities=[fake_probe, *get_internal_activities()],
                    workflow_runner=SandboxedWorkflowRunner(
                        restrictions=get_sandbox_restrictions()
                    ),
                ):
                    handle: Any = await environment.client.start_workflow(
                        workflow_class,
                        "probe-1",
                        id="filesystem-diagnostic-test",
                        task_queue="feature-coder-test",
                    )
                    raw: Any = await handle.result()
        finally:
            await environment.shutdown()

        if isinstance(raw, dict) and set(raw) == {"result"}:
            raw = raw["result"]
        self.assertIsInstance(raw, list)
        self.assertEqual(len(raw), 2)
        first = raw[0]
        if isinstance(first, dict):
            self.assertEqual(first["image"], "rust:1-bookworm")
            self.assertFalse(first["ok"])
        else:
            self.assertEqual(first, expected[0])


if __name__ == "__main__":
    unittest.main()
