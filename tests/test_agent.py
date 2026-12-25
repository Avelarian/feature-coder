import os
import unittest
from unittest.mock import patch

from mistralai import agents

from feature_coder.agent import (
    DEFAULT_BACKEND_SANDBOX_IMAGE,
    DEFAULT_FRONTEND_SANDBOX_IMAGE,
    SANDBOX_PYTHON_SETUP,
    SANDBOX_SETUP_TIMEOUT_SECONDS,
    build_coder_agent,
    project_for_ticket,
)
from feature_coder.agent_hooks import UsageMeterHook
from feature_coder.models import Ticket


def make_ticket(checks: tuple[str, ...] | None = None) -> Ticket:
    return Ticket(id="T1", title="Ticket", scope="src/**", checks=checks)


class TestCoderAgent(unittest.TestCase):
    def test_project_selection_uses_required_checks(self) -> None:
        self.assertEqual(project_for_ticket(make_ticket()), "backend")
        self.assertEqual(project_for_ticket(make_ticket(("backend",))), "backend")
        self.assertEqual(
            project_for_ticket(make_ticket(("backend", "frontend"))),
            "frontend",
        )

    def test_backend_uses_official_default_image(self) -> None:
        with (
            patch.dict(
                os.environ,
                {
                    "CODER_BACKEND_SANDBOX_IMAGE": "",
                    "CODER_FRONTEND_SANDBOX_IMAGE": "",
                },
            ),
            patch("feature_coder.agent.agents.MistralSandbox") as sandbox_class,
            patch("feature_coder.agent.agents.Agent"),
        ):
            build_coder_agent(project="backend")

        self.assertEqual(DEFAULT_BACKEND_SANDBOX_IMAGE, "docker.io/library/rust:1-bookworm")
        self.assertEqual(
            sandbox_class.call_args.kwargs["image"],
            "docker.io/library/rust:1-bookworm",
        )
        self.assertEqual(
            sandbox_class.call_args.kwargs["setup_script"],
            SANDBOX_PYTHON_SETUP,
        )
        self.assertEqual(
            sandbox_class.call_args.kwargs["setup_script_timeout_seconds"],
            SANDBOX_SETUP_TIMEOUT_SECONDS,
        )

    def test_frontend_uses_official_default_image(self) -> None:
        with (
            patch.dict(
                os.environ,
                {
                    "CODER_BACKEND_SANDBOX_IMAGE": "",
                    "CODER_FRONTEND_SANDBOX_IMAGE": "",
                },
            ),
            patch("feature_coder.agent.agents.MistralSandbox") as sandbox_class,
            patch("feature_coder.agent.agents.Agent"),
        ):
            build_coder_agent(project="frontend")

        self.assertEqual(DEFAULT_FRONTEND_SANDBOX_IMAGE, "docker.io/library/node:22-bookworm")
        self.assertEqual(
            sandbox_class.call_args.kwargs["image"],
            "docker.io/library/node:22-bookworm",
        )
        self.assertEqual(
            sandbox_class.call_args.kwargs["setup_script"],
            SANDBOX_PYTHON_SETUP,
        )
        self.assertEqual(
            sandbox_class.call_args.kwargs["setup_script_timeout_seconds"],
            SANDBOX_SETUP_TIMEOUT_SECONDS,
        )

    def test_python_bootstrap_is_conditional_and_pinned(self) -> None:
        self.assertTrue(SANDBOX_PYTHON_SETUP.startswith("set -e\n"))
        self.assertIn("sys.version_info >= (3, 12)", SANDBOX_PYTHON_SETUP)
        self.assertIn(
            "https://github.com/astral-sh/uv/releases/download/0.13.13/uv-installer.sh",
            SANDBOX_PYTHON_SETUP,
        )
        self.assertIn(
            "INSTALLER_DOWNLOAD_URL=https://github.com/astral-sh/uv/releases/download/0.13.13",
            SANDBOX_PYTHON_SETUP,
        )
        self.assertIn("uv python install 3.12.16 --no-config", SANDBOX_PYTHON_SETUP)
        self.assertIn(
            "UV_PYTHON_INSTALL_MIRROR=https://github.com/astral-sh/"
            "python-build-standalone/releases/download",
            SANDBOX_PYTHON_SETUP,
        )
        self.assertIn(
            'ln -sf "$(uv python find 3.12.16)" /usr/local/bin/python3',
            SANDBOX_PYTHON_SETUP,
        )
        self.assertEqual(SANDBOX_SETUP_TIMEOUT_SECONDS, 900)
        self.assertNotIn("sudo", SANDBOX_PYTHON_SETUP)
        self.assertNotIn("ghcr.io", SANDBOX_PYTHON_SETUP)
        self.assertNotIn("releases.astral.sh", SANDBOX_PYTHON_SETUP)

    def test_frontend_image_env_overrides_default(self) -> None:
        with (
            patch.dict(
                os.environ,
                {"CODER_FRONTEND_SANDBOX_IMAGE": "docker.io/acme/frontend:1"},
            ),
            patch("feature_coder.agent.agents.MistralSandbox") as sandbox_class,
            patch("feature_coder.agent.agents.Agent"),
        ):
            build_coder_agent(project="frontend")

        self.assertEqual(
            sandbox_class.call_args.kwargs["image"],
            "docker.io/acme/frontend:1",
        )

    def test_no_binding_or_push_instructions_even_with_worker_token(self) -> None:
        setup = "git clone https://github.com/Avelarian/fambank.git /workspace/fambank"
        with (
            patch.dict(
                os.environ,
                {
                    "GITHUB_TOKEN": "secret-token",
                    "CODER_BACKEND_SANDBOX_IMAGE": "docker.io/acme/backend:1",
                },
            ),
            patch("feature_coder.agent.agents.MistralSandbox") as sandbox_class,
            patch("feature_coder.agent.agents.Agent") as agent_class,
        ):
            build_coder_agent(setup_script=setup, project="backend")

        sandbox_kwargs = sandbox_class.call_args.kwargs
        self.assertEqual(sandbox_kwargs["image"], "docker.io/acme/backend:1")
        self.assertEqual(sandbox_kwargs["network"], agents.Network.all())
        self.assertEqual(sandbox_kwargs["header_bindings"], ())
        self.assertEqual(sandbox_kwargs["setup_script"], SANDBOX_PYTHON_SETUP + setup)
        self.assertEqual(
            sandbox_kwargs["setup_script_timeout_seconds"],
            SANDBOX_SETUP_TIMEOUT_SECONDS,
        )
        self.assertNotIn("secret-token", sandbox_kwargs["setup_script"])
        instructions = agent_class.call_args.kwargs["instructions"]
        self.assertIn("Do not commit or push", instructions)
        self.assertNotIn("Commit and push on the ticket branch only", instructions)

    def test_usage_meter_hook_is_registered(self) -> None:
        with (
            patch("feature_coder.agent.agents.MistralSandbox"),
            patch("feature_coder.agent.agents.Agent") as agent_class,
        ):
            build_coder_agent()

        hooks = agent_class.call_args.kwargs["hooks"]
        self.assertTrue(any(isinstance(hook, UsageMeterHook) for hook in hooks))

    def test_truncation_hook_is_registered(self) -> None:
        from feature_coder.truncation import ToolResultTruncationHook

        with (
            patch("feature_coder.agent.agents.MistralSandbox"),
            patch("feature_coder.agent.agents.Agent") as agent_class,
        ):
            build_coder_agent()

        hooks = agent_class.call_args.kwargs["hooks"]
        self.assertTrue(any(isinstance(hook, ToolResultTruncationHook) for hook in hooks))

    def test_budget_passed_to_usage_meter_hook(self) -> None:
        from feature_coder.agent_hooks import BudgetTracker

        tracker = BudgetTracker()
        with (
            patch("feature_coder.agent.agents.MistralSandbox"),
            patch("feature_coder.agent.agents.Agent") as agent_class,
        ):
            build_coder_agent(budget_eur=0.5, budget_tracker=tracker)

        hooks = agent_class.call_args.kwargs["hooks"]
        meter = next(h for h in hooks if isinstance(h, UsageMeterHook))
        self.assertEqual(meter._budget_eur, 0.5)
        self.assertIs(meter._budget_tracker, tracker)

    def test_structured_output_hook_added_when_output_model_provided(self) -> None:
        from pydantic import BaseModel

        class TestOutput(BaseModel):
            report: str

        with (
            patch("feature_coder.agent.agents.MistralSandbox"),
            patch("feature_coder.agent.agents.Agent") as agent_class,
        ):
            build_coder_agent(output_model=TestOutput)

        hooks = agent_class.call_args.kwargs["hooks"]
        hook_types = [type(h).__name__ for h in hooks]
        self.assertTrue(
            any("StructuredOutputHook" in name for name in hook_types),
            f"Expected StructuredOutputHook in {hook_types}",
        )

    def test_no_structured_output_hook_by_default(self) -> None:
        with (
            patch("feature_coder.agent.agents.MistralSandbox"),
            patch("feature_coder.agent.agents.Agent") as agent_class,
        ):
            build_coder_agent()

        hooks = agent_class.call_args.kwargs["hooks"]
        hook_types = [type(h).__name__ for h in hooks]
        self.assertFalse(any("StructuredOutputHook" in name for name in hook_types))

    def test_diff_extractor_hook_added_when_provided(self) -> None:
        from feature_coder.sandbox_diff import SandboxDiffExtractor, SandboxDiffExtractorHook

        ext = SandboxDiffExtractor()
        with (
            patch("feature_coder.agent.agents.MistralSandbox"),
            patch("feature_coder.agent.agents.Agent") as agent_class,
        ):
            build_coder_agent(diff_extractor=ext)

        hooks = agent_class.call_args.kwargs["hooks"]
        self.assertTrue(any(isinstance(hook, SandboxDiffExtractorHook) for hook in hooks))

    def test_no_diff_extractor_hook_by_default(self) -> None:
        from feature_coder.sandbox_diff import SandboxDiffExtractorHook

        with (
            patch("feature_coder.agent.agents.MistralSandbox"),
            patch("feature_coder.agent.agents.Agent") as agent_class,
        ):
            build_coder_agent()

        hooks = agent_class.call_args.kwargs["hooks"]
        self.assertFalse(any(isinstance(hook, SandboxDiffExtractorHook) for hook in hooks))

    def test_instructions_say_edit_in_place(self) -> None:
        with (
            patch("feature_coder.agent.agents.MistralSandbox"),
            patch("feature_coder.agent.agents.Agent") as agent_class,
        ):
            build_coder_agent()

        instructions = agent_class.call_args.kwargs["instructions"]
        self.assertIn("Edit files in place", instructions)
        self.assertIn("Do not paste file contents", instructions)

    def test_unknown_model_fails_before_agent_construction(self) -> None:
        with (
            patch("feature_coder.agent.CODER_MODEL", "unknown-model"),
            patch("feature_coder.agent.agents.MistralSandbox"),
            patch("feature_coder.agent.agents.Agent") as agent_class,
        ):
            with self.assertRaisesRegex(ValueError, "no EUR price configured"):
                build_coder_agent()

        agent_class.assert_not_called()

    def test_unknown_project_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "unknown sandbox project"):
            build_coder_agent(project="other")

    def test_make_structured_output_hook_returns_hook(self) -> None:
        from pydantic import BaseModel

        from feature_coder.agent_hooks import make_structured_output_hook

        class TestOutput(BaseModel):
            report: str

        hook = make_structured_output_hook(TestOutput)
        self.assertIsInstance(hook, agents.Hook)
        self.assertIn("StructuredOutputHook", type(hook).__name__)


if __name__ == "__main__":
    unittest.main()
