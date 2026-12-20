import os
import unittest
from unittest.mock import patch

from mistralai import agents

from feature_coder.agent import (
    MissingSandboxImageError,
    build_coder_agent,
    project_for_ticket,
)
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

    def test_backend_image_is_required(self) -> None:
        with (
            patch("feature_coder.agent.BACKEND_SANDBOX_IMAGE", ""),
            patch("feature_coder.agent.agents.MistralSandbox") as sandbox_class,
        ):
            with self.assertRaisesRegex(
                MissingSandboxImageError,
                "CODER_BACKEND_SANDBOX_IMAGE missing",
            ):
                build_coder_agent(project="backend")

        sandbox_class.assert_not_called()

    def test_frontend_image_is_required(self) -> None:
        with (
            patch("feature_coder.agent.FRONTEND_SANDBOX_IMAGE", ""),
            patch("feature_coder.agent.agents.MistralSandbox") as sandbox_class,
        ):
            with self.assertRaisesRegex(
                MissingSandboxImageError,
                "CODER_FRONTEND_SANDBOX_IMAGE missing",
            ):
                build_coder_agent(project="frontend")

        sandbox_class.assert_not_called()

    def test_frontend_uses_its_own_public_image(self) -> None:
        with (
            patch("feature_coder.agent.FRONTEND_SANDBOX_IMAGE", "docker.io/acme/frontend:1"),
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
            patch.dict(os.environ, {"GITHUB_TOKEN": "secret-token"}),
            patch("feature_coder.agent.BACKEND_SANDBOX_IMAGE", "docker.io/acme/backend:1"),
            patch("feature_coder.agent.agents.MistralSandbox") as sandbox_class,
            patch("feature_coder.agent.agents.Agent") as agent_class,
        ):
            build_coder_agent(setup_script=setup, project="backend")

        sandbox_kwargs = sandbox_class.call_args.kwargs
        self.assertEqual(sandbox_kwargs["image"], "docker.io/acme/backend:1")
        self.assertEqual(sandbox_kwargs["network"], agents.Network.all())
        self.assertEqual(sandbox_kwargs["header_bindings"], ())
        self.assertEqual(sandbox_kwargs["setup_script"], setup)
        self.assertNotIn("secret-token", sandbox_kwargs["setup_script"])
        instructions = agent_class.call_args.kwargs["instructions"]
        self.assertIn("Do not commit or push", instructions)
        self.assertNotIn("Commit and push on the ticket branch only", instructions)

    def test_unknown_project_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "unknown sandbox project"):
            build_coder_agent(project="other")


if __name__ == "__main__":
    unittest.main()
