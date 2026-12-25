import unittest

from feature_coder.decisions import (
    MAX_ATTEMPTS,
    check_outcome,
    default_run_cap_eur,
    evaluate_checks,
    infra_backoff_seconds,
    is_capped,
    next_action,
    ready_ticket,
    remaining,
    required_checks,
    validate_no_cycles,
)
from feature_coder.models import CheckRun, Ticket


def t(tid: str, deps: tuple[str, ...] = (), checks: tuple[str, ...] | None = None) -> Ticket:
    return Ticket(id=tid, title=tid, scope="s", blocked_by=deps, checks=checks)


class TestCap(unittest.TestCase):
    def test_not_capped_below(self) -> None:
        self.assertFalse(is_capped(1.99, 2.0))

    def test_capped_at_cap(self) -> None:
        self.assertTrue(is_capped(2.0, 2.0))

    def test_capped_above(self) -> None:
        self.assertTrue(is_capped(5.0, 2.0))

    def test_default_run_cap_formula(self) -> None:
        self.assertAlmostEqual(default_run_cap_eur(6, 0.60), 4.32)
        self.assertAlmostEqual(default_run_cap_eur(2, 0.5), 1.2)
        self.assertAlmostEqual(default_run_cap_eur(0, 0.60), 0.0)


class TestNextAction(unittest.TestCase):
    def test_green_goes_next(self) -> None:
        self.assertEqual(next_action(True, 1), "next")

    def test_first_failure_fixes(self) -> None:
        self.assertEqual(next_action(False, 1), "fix")

    def test_second_failure_fixes(self) -> None:
        self.assertEqual(next_action(False, 2), "fix")

    def test_third_failure_blocked(self) -> None:
        self.assertEqual(next_action(False, MAX_ATTEMPTS), "blocked")


class TestOrdering(unittest.TestCase):
    def test_validate_no_cycles_accepts_dag(self) -> None:
        validate_no_cycles([t("T1"), t("T2", ("T1",)), t("T3", ("T1", "T2"))])

    def test_validate_no_cycles_rejects_cycle(self) -> None:
        with self.assertRaises(ValueError):
            validate_no_cycles([t("T1", ("T2",)), t("T2", ("T1",))])

    def test_ready_ticket_respects_deps(self) -> None:
        tickets = [t("T1"), t("T2", ("T1",)), t("T3")]
        first = ready_ticket(tickets, set())
        assert first is not None
        self.assertEqual(first.id, "T1")
        second = ready_ticket(tickets, {"T1"})
        assert second is not None
        self.assertEqual(second.id, "T2")
        self.assertIsNone(ready_ticket(tickets, {"T1", "T2", "T3"}))

    def test_remaining(self) -> None:
        tickets = [t("T1"), t("T2")]
        self.assertEqual([x.id for x in remaining(tickets, {"T1"})], ["T2"])


if __name__ == "__main__":
    unittest.main()


class TestCheckOutcome(unittest.TestCase):
    def test_green_is_ok(self) -> None:
        self.assertEqual(check_outcome("green"), "ok")

    def test_red_is_code_failure(self) -> None:
        self.assertEqual(check_outcome("red"), "code_failure")

    def test_pending_missing_timeout_are_infra(self) -> None:
        for state in ("pending", "missing", "timeout"):
            self.assertEqual(check_outcome(state), "infra")


class TestInfraBackoff(unittest.TestCase):
    def test_exponential_backoff_is_capped(self) -> None:
        self.assertEqual(
            [infra_backoff_seconds(attempt) for attempt in range(1, 7)],
            [5, 10, 20, 40, 60, 60],
        )


class TestRequiredChecks(unittest.TestCase):
    def test_defaults_to_backend_regardless_of_ticket_number(self) -> None:
        self.assertEqual(required_checks(t("T1")), ("backend",))
        self.assertEqual(required_checks(t("T5")), ("backend",))
        self.assertEqual(required_checks(t("T6")), ("backend",))
        self.assertEqual(required_checks(t("T7")), ("backend",))

    def test_explicit_checks_override_defaults(self) -> None:
        self.assertEqual(required_checks(t("T1", checks=("frontend",))), ("frontend",))
        self.assertEqual(
            required_checks(t("T6", checks=("backend", "frontend"))), ("backend", "frontend")
        )
        self.assertEqual(required_checks(t("T6", checks=())), ())

    def test_non_required_red_is_reported_and_ignored(self) -> None:
        runs = [
            CheckRun(name="backend", status="completed", conclusion="success", id=1),
            CheckRun(
                name="frontend",
                status="completed",
                conclusion="failure",
                log="frontend failed",
                id=2,
            ),
        ]
        result = evaluate_checks(runs, ("backend",))
        self.assertEqual(result.state, "green")
        self.assertIn("frontend", result.log)
        self.assertIn("ignored", result.log)

    def test_required_red_is_code_failure(self) -> None:
        runs = [
            CheckRun(name="backend", status="completed", conclusion="success", id=1),
            CheckRun(name="frontend", status="completed", conclusion="failure", id=2),
        ]
        self.assertEqual(evaluate_checks(runs, ("backend", "frontend")).state, "red")

    def test_missing_and_pending_required_checks_are_infra(self) -> None:
        pending = [CheckRun(name="backend", status="in_progress", id=1)]
        self.assertEqual(evaluate_checks(pending, ("backend",)).state, "pending")
        self.assertEqual(evaluate_checks([], ("backend",)).state, "missing")

    def test_latest_run_per_name_decides(self) -> None:
        runs = [
            CheckRun(
                name="backend",
                status="completed",
                conclusion="failure",
                id=1,
                started_at="2026-01-01T00:00:00Z",
            ),
            CheckRun(
                name="backend",
                status="completed",
                conclusion="success",
                id=2,
                started_at="2026-01-01T00:01:00Z",
            ),
        ]
        self.assertEqual(evaluate_checks(runs, ("backend",)).state, "green")
