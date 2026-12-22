"""Tests for the AI approver: agent builder, prompt, and result model."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from feature_coder.models import ApproverResult
from feature_coder.review import (
    APPROVER_INSTRUCTIONS,
    build_approver_agent,
    build_approver_prompt,
)


class TestApproverResult(unittest.TestCase):
    def test_approver_result_model(self) -> None:
        r = ApproverResult(
            approved=True,
            merged=True,
            comments="looks good",
            cost_eur=0.01,
        )
        self.assertTrue(r.approved)
        self.assertTrue(r.merged)
        self.assertEqual(r.comments, "looks good")
        self.assertEqual(r.cost_eur, 0.01)

    def test_approver_result_defaults(self) -> None:
        r = ApproverResult(approved=False, merged=False, comments="not safe")
        self.assertFalse(r.approved)
        self.assertFalse(r.merged)
        self.assertEqual(r.cost_eur, 0.0)


class TestApproverAgentBuilder(unittest.TestCase):
    def test_approver_no_sandbox(self) -> None:
        with patch("feature_coder.review.agents.Agent") as agent_class:
            build_approver_agent()
        kwargs = agent_class.call_args.kwargs
        self.assertNotIn("environment", kwargs)
        self.assertEqual(kwargs["max_iterations"], 1)

    def test_approver_has_usage_meter_hook(self) -> None:
        from feature_coder.agent_hooks import UsageMeterHook

        with patch("feature_coder.review.agents.Agent") as agent_class:
            build_approver_agent()
        hooks = agent_class.call_args.kwargs["hooks"]
        self.assertTrue(any(isinstance(h, UsageMeterHook) for h in hooks))

    def test_approver_instructions_mention_independence(self) -> None:
        self.assertIn("INDEPENDENT", APPROVER_INSTRUCTIONS)
        self.assertIn("rubber-stamp", APPROVER_INSTRUCTIONS.lower())

    def test_approver_unknown_model_fails(self) -> None:
        with (
            patch("feature_coder.review.APPROVER_MODEL", "unknown-model"),
            patch("feature_coder.review.agents.Agent") as agent_class,
        ):
            with self.assertRaisesRegex(ValueError, "no EUR price configured"):
                build_approver_agent()
        agent_class.assert_not_called()


class TestApproverPrompt(unittest.TestCase):
    def test_prompt_includes_all_context(self) -> None:
        prompt = build_approver_prompt(
            spec_body="Spec body",
            tickets_md="Tickets",
            diff="diff content",
            standards_summary="Standards summary",
            standards_findings="- error: file.rs:1 — issue",
            spec_summary="Spec summary",
            spec_findings="No findings.",
            danger_level="low",
            danger_reasons="no errors",
            ci_state="green",
            auto_merge=True,
        )
        self.assertIn("Spec body", prompt)
        self.assertIn("Tickets", prompt)
        self.assertIn("diff content", prompt)
        self.assertIn("Standards summary", prompt)
        self.assertIn("Spec summary", prompt)
        self.assertIn("low", prompt)
        self.assertIn("green", prompt)

    def test_prompt_auto_merge_true_authorizes_merge(self) -> None:
        prompt = build_approver_prompt(
            spec_body="Spec",
            tickets_md="Tickets",
            diff="diff",
            standards_summary="s",
            standards_findings="f",
            spec_summary="s",
            spec_findings="f",
            danger_level="low",
            danger_reasons="r",
            ci_state="green",
            auto_merge=True,
        )
        self.assertIn("authorized to approve and merge", prompt)
        self.assertNotIn("NOT authorized", prompt)

    def test_prompt_auto_merge_false_denies_merge(self) -> None:
        prompt = build_approver_prompt(
            spec_body="Spec",
            tickets_md="Tickets",
            diff="diff",
            standards_summary="s",
            standards_findings="f",
            spec_summary="s",
            spec_findings="f",
            danger_level="low",
            danger_reasons="r",
            ci_state="green",
            auto_merge=False,
        )
        self.assertIn("NOT authorized to merge", prompt)


if __name__ == "__main__":
    unittest.main()
