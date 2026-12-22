"""Tests for spec-level AI review: danger rating, agent builders, prompts."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from feature_coder.decisions import danger_rating
from feature_coder.models import (
    DangerRating,
    Finding,
    ReviewAxisResult,
    VerifyResult,
)
from feature_coder.review import (
    SPEC_INSTRUCTIONS,
    STANDARDS_INSTRUCTIONS,
    build_review_prompt,
    build_spec_reviewer,
    build_standards_reviewer,
)


def make_findings(*severities: str) -> tuple[Finding, ...]:
    return tuple(
        Finding(severity=s, file=f"file_{i}.rs", line=i, message=f"issue {i}")
        for i, s in enumerate(severities)
    )


def make_axis(axis: str, *severities: str) -> ReviewAxisResult:
    return ReviewAxisResult(
        axis=axis,
        findings=make_findings(*severities),
        summary=f"{axis} summary",
        cost_eur=0.0,
    )


def make_verify(static_ok: bool = True, ci_state: str = "green") -> VerifyResult:
    return VerifyResult(
        static_ok=static_ok,
        static_log="" if static_ok else "static failed",
        ci_state=ci_state,
        ci_log="" if ci_state == "green" else "ci failed",
    )


class TestDangerRating(unittest.TestCase):
    def test_low_when_no_findings_and_verify_green(self) -> None:
        rating = danger_rating(
            make_axis("standards"),
            make_axis("spec"),
            make_verify(),
        )
        self.assertEqual(rating.level, "low")

    def test_high_when_error_on_standards(self) -> None:
        rating = danger_rating(
            make_axis("standards", "error"),
            make_axis("spec"),
            make_verify(),
        )
        self.assertEqual(rating.level, "high")
        self.assertIn("issue 0", rating.reasons)

    def test_high_when_error_on_spec(self) -> None:
        rating = danger_rating(
            make_axis("standards"),
            make_axis("spec", "error"),
            make_verify(),
        )
        self.assertEqual(rating.level, "high")

    def test_high_when_verify_static_fails(self) -> None:
        rating = danger_rating(
            make_axis("standards"),
            make_axis("spec"),
            make_verify(static_ok=False),
        )
        self.assertEqual(rating.level, "high")
        self.assertIn("verify failed", rating.reasons)

    def test_high_when_verify_ci_not_green(self) -> None:
        rating = danger_rating(
            make_axis("standards"),
            make_axis("spec"),
            make_verify(ci_state="red"),
        )
        self.assertEqual(rating.level, "high")

    def test_medium_when_warnings_present(self) -> None:
        rating = danger_rating(
            make_axis("standards", "warning"),
            make_axis("spec"),
            make_verify(),
        )
        self.assertEqual(rating.level, "medium")
        self.assertIn("issue 0", rating.reasons)

    def test_medium_when_warnings_on_both_axes(self) -> None:
        rating = danger_rating(
            make_axis("standards", "warning"),
            make_axis("spec", "warning", "info"),
            make_verify(),
        )
        self.assertEqual(rating.level, "medium")

    def test_info_findings_do_not_affect_rating(self) -> None:
        rating = danger_rating(
            make_axis("standards", "info", "info"),
            make_axis("spec", "info"),
            make_verify(),
        )
        self.assertEqual(rating.level, "low")

    def test_errors_take_precedence_over_warnings(self) -> None:
        rating = danger_rating(
            make_axis("standards", "warning", "error"),
            make_axis("spec", "warning"),
            make_verify(),
        )
        self.assertEqual(rating.level, "high")

    def test_many_errors_truncated_in_reasons(self) -> None:
        rating = danger_rating(
            make_axis("standards", "error", "error", "error", "error", "error"),
            make_axis("spec"),
            make_verify(),
        )
        self.assertEqual(rating.level, "high")
        self.assertIn("and 2 more", rating.reasons)

    def test_verify_empty_ci_state_treated_as_green(self) -> None:
        rating = danger_rating(
            make_axis("standards"),
            make_axis("spec"),
            make_verify(ci_state=""),
        )
        self.assertEqual(rating.level, "low")


class TestReviewAgentBuilders(unittest.TestCase):
    def test_standards_reviewer_no_sandbox(self) -> None:
        with patch("feature_coder.review.agents.Agent") as agent_class:
            build_standards_reviewer()
        kwargs = agent_class.call_args.kwargs
        self.assertNotIn("environment", kwargs)
        self.assertEqual(kwargs["max_iterations"], 5)

    def test_spec_reviewer_no_sandbox(self) -> None:
        with patch("feature_coder.review.agents.Agent") as agent_class:
            build_spec_reviewer()
        kwargs = agent_class.call_args.kwargs
        self.assertNotIn("environment", kwargs)
        self.assertEqual(kwargs["max_iterations"], 5)

    def test_standards_instructions_mention_security(self) -> None:
        self.assertIn("security", STANDARDS_INSTRUCTIONS.lower())
        self.assertIn("error", STANDARDS_INSTRUCTIONS.lower())

    def test_spec_instructions_mention_acceptance_criteria(self) -> None:
        self.assertIn("acceptance criteria", SPEC_INSTRUCTIONS.lower())
        self.assertIn("scope", SPEC_INSTRUCTIONS.lower())

    def test_unknown_model_fails(self) -> None:
        with (
            patch("feature_coder.review.REVIEW_MODEL", "unknown-model"),
            patch("feature_coder.review.agents.Agent") as agent_class,
        ):
            with self.assertRaisesRegex(ValueError, "no EUR price configured"):
                build_standards_reviewer()
        agent_class.assert_not_called()


class TestReviewPrompt(unittest.TestCase):
    def test_prompt_includes_all_context(self) -> None:
        prompt = build_review_prompt(
            spec_body="Spec body",
            tickets_md="Tickets markdown",
            agents_md="AGENTS.md content",
            diff="diff --git a/foo b/foo",
            verify_log="static: OK\nci: green",
        )
        self.assertIn("Spec body", prompt)
        self.assertIn("Tickets markdown", prompt)
        self.assertIn("AGENTS.md content", prompt)
        self.assertIn("diff --git", prompt)
        self.assertIn("static: OK", prompt)


class TestDangerRatingModel(unittest.TestCase):
    def test_danger_rating_model(self) -> None:
        r = DangerRating(level="high", reasons="test reason")
        self.assertEqual(r.level, "high")
        self.assertEqual(r.reasons, "test reason")


if __name__ == "__main__":
    unittest.main()
