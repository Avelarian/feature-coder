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

from feature_coder.activities.sandbox_diagnostic import (
    SandboxProbeResult,
    _setup_script,
    probe_sandbox,
)
from feature_coder.agent import (
    DEFAULT_BACKEND_SANDBOX_IMAGE,
    DEFAULT_FRONTEND_SANDBOX_IMAGE,
)
from feature_coder.workflows.sandbox_diagnostic import SandboxDiagnosticWorkflow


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


class TestSandboxDiagnostic(unittest.IsolatedAsyncioTestCase):
    def test_setup_scripts_use_public_reads_and_project_tools(self) -> None:
        for project in ("backend", "frontend"):
            script = _setup_script(project)
            self.assertIn("set -eux", script)
            self.assertIn("GIT_TERMINAL_PROMPT=0", script)
            self.assertIn(
                "git ls-remote https://github.com/Avelarian/fambank.git HEAD",
                script,
            )
            self.assertIn("https://crates.io/api/v1/crates/serde", script)
            self.assertIn("https://registry.npmjs.org/react/latest", script)

        backend = _setup_script("backend")
        self.assertIn("rustup component add rustfmt clippy", backend)
        self.assertIn("rustfmt --version", backend)
        self.assertIn("cargo clippy --version", backend)
        self.assertNotIn("node --version", backend)

        frontend = _setup_script("frontend")
        self.assertIn("node --version", frontend)
        self.assertIn("npm --version", frontend)
        self.assertNotIn("rustup", frontend)

        with self.assertRaisesRegex(ValueError, "unknown sandbox project"):
            _setup_script("other")

    async def test_probe_starts_and_cancels_both_official_images_without_model_run(self) -> None:
        backend, backend_session = make_agent("backend-session")
        frontend, frontend_session = make_agent("frontend-session")
        sandboxes = [MagicMock(), MagicMock()]

        with (
            patch("mistralai.agents.MistralSandbox", side_effect=sandboxes) as sandbox_class,
            patch(
                "mistralai.agents.Agent",
                side_effect=[backend, frontend],
            ) as agent_class,
            patch("feature_coder.gitio._agent_model_key"),
        ):
            results = await probe_sandbox("probe-1")

        self.assertEqual([result.project for result in results], ["backend", "frontend"])
        self.assertTrue(all(result.ok for result in results))
        self.assertEqual(
            [result.session_id for result in results],
            ["backend-session", "frontend-session"],
        )
        self.assertTrue(all(result.duration_seconds >= 0 for result in results))
        backend_session.cancel.assert_awaited_once_with()
        frontend_session.cancel.assert_awaited_once_with()
        backend.run.assert_not_called()
        frontend.run.assert_not_called()

        expected_images = [DEFAULT_BACKEND_SANDBOX_IMAGE, DEFAULT_FRONTEND_SANDBOX_IMAGE]
        for index, project in enumerate(("backend", "frontend")):
            sandbox_kwargs = sandbox_class.call_args_list[index].kwargs
            self.assertEqual(sandbox_kwargs["image"], expected_images[index])
            self.assertEqual(sandbox_kwargs["network"], agents.Network.all())
            self.assertEqual(sandbox_kwargs["header_bindings"], ())
            self.assertEqual(sandbox_kwargs["setup_script"], _setup_script(project))
            self.assertEqual(sandbox_kwargs["ttl_seconds"], 600)
            self.assertIs(agent_class.call_args_list[index].kwargs["environment"], sandboxes[index])

        self.assertEqual(
            backend.start_session.await_args.kwargs["idempotency_key"],
            "sandbox-diagnostic-b-probe-1-backend",
        )
        self.assertEqual(
            frontend.start_session.await_args.kwargs["idempotency_key"],
            "sandbox-diagnostic-b-probe-1-frontend",
        )

    async def test_probe_reports_an_error_and_still_checks_the_other_image(self) -> None:
        backend, backend_session = make_agent("unused", RuntimeError("backend setup failed"))
        frontend, frontend_session = make_agent("frontend-session")

        with (
            patch("mistralai.agents.MistralSandbox"),
            patch("mistralai.agents.Agent", side_effect=[backend, frontend]),
            patch("feature_coder.gitio._agent_model_key"),
        ):
            results = await probe_sandbox("probe-2")

        self.assertFalse(results[0].ok)
        self.assertEqual(results[0].error_type, "RuntimeError")
        self.assertEqual(results[0].error_message, "backend setup failed")
        self.assertTrue(results[1].ok)
        backend_session.cancel.assert_not_awaited()
        frontend_session.cancel.assert_awaited_once_with()

    async def test_workflow_delegates_to_probe(self) -> None:
        expected = [
            SandboxProbeResult(project="backend", ok=True, session_id="backend-session"),
            SandboxProbeResult(project="frontend", ok=True, session_id="frontend-session"),
        ]

        @temporalio.activity.defn(name="probe_sandbox")
        async def fake_probe(probe_id: str) -> list[SandboxProbeResult]:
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
                        id="sandbox-diagnostic-b-test",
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
            self.assertEqual(first["project"], "backend")
            self.assertEqual(first["session_id"], "backend-session")
        else:
            self.assertEqual(first, expected[0])


if __name__ == "__main__":
    unittest.main()
