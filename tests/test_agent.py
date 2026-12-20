import os
import unittest
from unittest.mock import patch

from mistralai import agents

from feature_coder.agent import build_coder_agent


class TestCoderAgent(unittest.TestCase):
    def test_push_repo_always_uses_github_binding(self) -> None:
        with (
            patch.dict(os.environ, {"GITHUB_TOKEN": "secret-token"}),
            patch("feature_coder.agent.agents.MistralSandbox") as sandbox_class,
            patch("feature_coder.agent.agents.Agent"),
        ):
            build_coder_agent(
                setup_script="git clone https://github.com/Avelarian/fambank.git",
                push_repo=True,
            )

        bindings = sandbox_class.call_args.kwargs["header_bindings"]
        self.assertEqual(len(bindings), 1)
        self.assertIsInstance(bindings[0], agents.GitHubBinding)

    def test_setup_script_is_passed_without_credentials(self) -> None:
        setup = "git clone https://github.com/Avelarian/fambank.git /workspace/fambank"
        with (
            patch.dict(os.environ, {"GITHUB_TOKEN": "secret-token"}),
            patch("feature_coder.agent.agents.MistralSandbox") as sandbox_class,
            patch("feature_coder.agent.agents.Agent"),
        ):
            build_coder_agent(setup_script=setup, push_repo=True)

        self.assertEqual(sandbox_class.call_args.kwargs["setup_script"], setup)
        self.assertNotIn("secret-token", sandbox_class.call_args.kwargs["setup_script"])


if __name__ == "__main__":
    unittest.main()
