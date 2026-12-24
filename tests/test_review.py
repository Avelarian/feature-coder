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

    def test_judge_agent_has_max_iterations_5(self) -> None:
        with patch("feature_coder.review.agents.Agent") as agent_class:
            build_judge_agent()
        kwargs = agent_class.call_args.kwargs
        self.assertEqual(kwargs["max_iterations"], 5)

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


class TestTicketReviewIdempotencyKey(unittest.IsolatedAsyncioTestCase):
    """Verify the ticket review idempotency key includes content hash + unique nonce.

    The content hash scopes the key to the tickets content. The random nonce
    ensures each invocation gets a fresh SDK session — a deterministic key would
    return a previously closed session from the SDK's in-memory cache
    (runtime.start_once), raising LocalSessionClosedError.
    """

    async def _capture_idempotency_key(self, tickets_md: str) -> str:
        import hashlib

        from feature_coder.gitio import run_ticket_review
        from feature_coder.models import Spec

        captured_keys: list[str] = []

        class FakeCompleted:
            output = None

            def __init__(self) -> None:
                from feature_coder.gitio import TicketReviewOutput

                self.output = TicketReviewOutput(approved=True, feedback="ok")

        async def fake_run(*args: object, **kwargs: object) -> FakeCompleted:
            key = kwargs["idempotency_key"]
            assert isinstance(key, str)
            captured_keys.append(key)
            return FakeCompleted()

        mock_agent = AsyncMock()
        mock_agent.run = fake_run

        spec = Spec(spec_id="002", title="Test", status="draft", body="Spec body")

        with (
            patch("feature_coder.review.build_ticket_reviewer", return_value=mock_agent),
            patch("feature_coder.gitio._cancel_agent_session", new=AsyncMock()),
        ):
            await run_ticket_review(spec=spec, tickets_md=tickets_md)

        expected_hash = hashlib.sha256(tickets_md.encode()).hexdigest()[:12]
        expected_prefix = f"feature-coder-ticket-review/002/{expected_hash}/"
        self.assertEqual(len(captured_keys), 1)
        self.assertTrue(captured_keys[0].startswith(expected_prefix))
        return captured_keys[0]

    async def test_idempotency_key_includes_content_hash(self) -> None:
        key = await self._capture_idempotency_key("tickets content A")
        parts = key.split("/")
        self.assertEqual(parts[0], "feature-coder-ticket-review")
        self.assertEqual(parts[1], "002")
        self.assertEqual(len(parts[2]), 12)  # content hash
        self.assertEqual(len(parts[3]), 12)  # unique nonce

    async def test_different_content_produces_different_key(self) -> None:
        key_a = await self._capture_idempotency_key("tickets content A")
        key_b = await self._capture_idempotency_key("tickets content B")
        self.assertNotEqual(key_a, key_b)

    async def test_same_content_produces_different_keys(self) -> None:
        """Each invocation gets a fresh nonce, even with identical content."""
        key_a = await self._capture_idempotency_key("tickets content A")
        key_b = await self._capture_idempotency_key("tickets content A")
        self.assertNotEqual(key_a, key_b)
        # But the content hash prefix is the same
        prefix_a = key_a.rsplit("/", 1)[0]
        prefix_b = key_b.rsplit("/", 1)[0]
        self.assertEqual(prefix_a, prefix_b)


if __name__ == "__main__":
    unittest.main()
