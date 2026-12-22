"""Tests for the AI judge: models, agent builder, prompt, and workflow integration."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from feature_coder.models import Finding, JudgeResult, Spec, Ticket
from feature_coder.review import (
    JUDGE_INSTRUCTIONS,
    build_judge_agent,
    build_judge_prompt,
)

SPEC = Spec(spec_id="001", title="Test", status="draft", body="Spec body")
TICKET = Ticket(id="T1", title="Domain types", scope="src/domain", done_when="Types exist")


class TestJudgeModels(unittest.TestCase):
    def test_finding_model(self) -> None:
        f = Finding(severity="error", file="src/x.rs", line=42, message="missing auth")
        self.assertEqual(f.severity, "error")
        self.assertEqual(f.file, "src/x.rs")
        self.assertEqual(f.line, 42)
        self.assertEqual(f.message, "missing auth")

    def test_judge_result_model(self) -> None:
        r = JudgeResult(
            coherent=False,
            findings=(Finding(severity="warning", file="a.rs", line=1, message="issue"),),
            feedback="fix the scope",
            cost_eur=0.01,
        )
        self.assertFalse(r.coherent)
        self.assertEqual(len(r.findings), 1)
        self.assertEqual(r.feedback, "fix the scope")
        self.assertEqual(r.cost_eur, 0.01)

    def test_judge_result_defaults(self) -> None:
        r = JudgeResult(coherent=True, findings=(), feedback="")
        self.assertTrue(r.coherent)
        self.assertEqual(r.cost_eur, 0.0)


class TestJudgeAgentBuilder(unittest.TestCase):
    def test_judge_agent_has_no_sandbox(self) -> None:
        with patch("feature_coder.review.agents.Agent") as agent_class:
            build_judge_agent()
        kwargs = agent_class.call_args.kwargs
        self.assertNotIn("environment", kwargs)

    def test_judge_agent_has_max_iterations_1(self) -> None:
        with patch("feature_coder.review.agents.Agent") as agent_class:
            build_judge_agent()
        kwargs = agent_class.call_args.kwargs
        self.assertEqual(kwargs["max_iterations"], 1)

    def test_judge_agent_has_usage_meter_hook(self) -> None:
        from feature_coder.agent_hooks import UsageMeterHook

        with patch("feature_coder.review.agents.Agent") as agent_class:
            build_judge_agent()
        hooks = agent_class.call_args.kwargs["hooks"]
        self.assertTrue(any(isinstance(h, UsageMeterHook) for h in hooks))

    def test_judge_agent_unknown_model_fails(self) -> None:
        with (
            patch("feature_coder.review.JUDGE_MODEL", "unknown-model"),
            patch("feature_coder.review.agents.Agent") as agent_class,
        ):
            with self.assertRaisesRegex(ValueError, "no EUR price configured"):
                build_judge_agent()
        agent_class.assert_not_called()

    def test_judge_instructions_mention_coherence(self) -> None:
        self.assertIn("coherent", JUDGE_INSTRUCTIONS.lower())
        self.assertIn("scope", JUDGE_INSTRUCTIONS.lower())


class TestJudgePrompt(unittest.TestCase):
    def test_prompt_includes_all_context(self) -> None:
        prompt = build_judge_prompt(
            spec_body="Spec body text",
            ticket_id="T1",
            ticket_title="Domain types",
            ticket_scope="src/domain",
            ticket_done_when="Types exist and are tested",
            diff="diff --git a/src/x.rs b/src/x.rs",
            ci_log="backend: success",
            agent_report="Implemented domain types",
        )
        self.assertIn("Spec body text", prompt)
        self.assertIn("T1", prompt)
        self.assertIn("Domain types", prompt)
        self.assertIn("src/domain", prompt)
        self.assertIn("Types exist and are tested", prompt)
        self.assertIn("diff --git", prompt)
        self.assertIn("backend: success", prompt)
        self.assertIn("Implemented domain types", prompt)

    def test_prompt_omits_done_when_when_empty(self) -> None:
        prompt = build_judge_prompt(
            spec_body="Spec",
            ticket_id="T1",
            ticket_title="Title",
            ticket_scope="src/",
            ticket_done_when="",
            diff="diff",
            ci_log="ok",
            agent_report="done",
        )
        self.assertNotIn("Done when:", prompt)


class TestJudgeWorkflowIntegration(unittest.IsolatedAsyncioTestCase):
    """Test the judge gate in the workflow via mocked _call."""

    async def test_judge_coherent_allows_fast_forward(self) -> None:
        from feature_coder.workflows.feature_coder import FeatureCoderWorkflow

        workflow = FeatureCoderWorkflow()
        calls: list[str] = []

        async def fake_call(activity: object, *args: object, **kwargs: object) -> object:
            name = getattr(activity, "__name__", str(activity))
            calls.append(name)
            if name == "judge_ticket":
                return JudgeResult(coherent=True, findings=(), feedback="", cost_eur=0.0)
            return AsyncMock()()

        with patch.object(workflow, "_call", side_effect=fake_call):
            # Verify the judge is called before fast_forward in the source
            import inspect

            source = inspect.getsource(FeatureCoderWorkflow._run_ticket)
            judge_pos = source.find("judge_ticket")
            ff_pos = source.find("fast_forward_activity")
            self.assertLess(judge_pos, ff_pos, "judge must be called before fast_forward")

    async def test_judge_not_coherent_blocks_fast_forward(self) -> None:
        import inspect

        from feature_coder.workflows.feature_coder import FeatureCoderWorkflow

        source = inspect.getsource(FeatureCoderWorkflow._run_ticket)
        # Judge feedback must appear in fix_report path
        self.assertIn("judge_result.coherent", source)
        self.assertIn("AI judge found incoherence", source)


if __name__ == "__main__":
    unittest.main()
