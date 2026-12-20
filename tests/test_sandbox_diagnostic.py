import unittest
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import temporalio.activity
from mistralai import agents
from mistralai.workflows import prepare_workflows
from mistralai.workflows.core.sandbox import get_sandbox_restrictions
from mistralai.workflows.testing.test_worker import get_internal_activities
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker
from temporalio.worker.workflow_sandbox import SandboxedWorkflowRunner

from feature_coder.activities.sandbox_diagnostic import SandboxProbeResult, probe_sandbox
from feature_coder.workflows.sandbox_diagnostic import SandboxDiagnosticWorkflow


class TestSandboxDiagnostic(unittest.IsolatedAsyncioTestCase):
    async def test_probe_cancels_session_without_model_run(self) -> None:
        session = MagicMock()
        session.id = "session-id"
        session.cancel = AsyncMock()
        agent = MagicMock()
        agent.start_session = AsyncMock(return_value=session)
        agent.run = MagicMock()

        with (
            patch("mistralai.agents.MistralSandbox") as sandbox_class,
            patch(
                "mistralai.agents.Agent",
                return_value=agent,
            ) as agent_class,
            patch("feature_coder.gitio._agent_model_key"),
        ):
            result = await probe_sandbox("probe-1")

        self.assertTrue(result.ok)
        self.assertEqual(result.session_id, "session-id")
        self.assertEqual(result.error_type, "")
        agent.start_session.assert_awaited_once_with(idempotency_key="sandbox-diagnostic-probe-1")
        session.cancel.assert_awaited_once_with()
        agent.run.assert_not_called()
        sandbox_kwargs = sandbox_class.call_args.kwargs
        self.assertEqual(sandbox_kwargs["network"], agents.Network.none())
        self.assertEqual(sandbox_kwargs["header_bindings"], ())
        self.assertEqual(sandbox_kwargs["setup_script"], "pwd")
        self.assertEqual(sandbox_kwargs["ttl_seconds"], 600)
        self.assertEqual(agent_class.call_args.kwargs["environment"], sandbox_class.return_value)

    async def test_probe_returns_error_without_model_run(self) -> None:
        agent = MagicMock()
        agent.start_session = AsyncMock(
            side_effect=RuntimeError("Sandbox Proxy initial setup failed")
        )
        agent.run = MagicMock()

        with (
            patch("mistralai.agents.MistralSandbox"),
            patch(
                "mistralai.agents.Agent",
                return_value=agent,
            ),
            patch("feature_coder.gitio._agent_model_key"),
        ):
            result = await probe_sandbox("probe-2")

        self.assertFalse(result.ok)
        self.assertEqual(result.error_type, "RuntimeError")
        self.assertEqual(result.error_message, "Sandbox Proxy initial setup failed")
        agent.run.assert_not_called()

    async def test_workflow_delegates_to_probe(self) -> None:
        expected = SandboxProbeResult(ok=True, session_id="session-id")

        @temporalio.activity.defn(name="probe_sandbox")
        async def fake_probe(probe_id: str) -> SandboxProbeResult:
            self.assertEqual(probe_id, "probe-1")
            return expected

        environment = await WorkflowEnvironment.start_time_skipping()
        try:
            with prepare_workflows([SandboxDiagnosticWorkflow]) as prepared:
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
                        id="sandbox-diagnostic-test",
                        task_queue="feature-coder-test",
                    )
                    raw: Any = await handle.result()
        finally:
            await environment.shutdown()

        if isinstance(raw, dict) and set(raw) == {"result"}:
            raw = raw["result"]
        if isinstance(raw, dict):
            self.assertEqual(raw["ok"], True)
            self.assertEqual(raw["session_id"], "session-id")
        else:
            self.assertEqual(raw, expected)


if __name__ == "__main__":
    unittest.main()
