import unittest

from feature_coder.models import SpecPrUpdate
from feature_coder.pr_body import render_pr_body


def update(
    execution_id: str,
    cost_eur: float,
    tickets: tuple[str, ...] = ("T1",),
    *,
    status: str = "paused_max_tickets",
    create: bool = True,
) -> SpecPrUpdate:
    return SpecPrUpdate(
        spec_id="001",
        status=status,
        integrated_ticket_ids=tickets,
        execution_id=execution_id,
        run_cost_eur=cost_eur,
        create=create,
    )


class TestPrBody(unittest.TestCase):
    def test_lists_all_integrated_tickets_and_accumulates_run_costs(self) -> None:
        first = render_pr_body(None, update("run-1", 0.1, ("T1", "T2")))
        second = render_pr_body(
            first,
            update("run-2", 0.2, ("T1", "T2", "T3")),
        )

        self.assertIn("- T1: integrated", second)
        self.assertIn("- T2: integrated", second)
        self.assertIn("- T3: integrated", second)
        self.assertIn("Total recorded cost: EUR 0.3000", second)

    def test_same_execution_replaces_its_cost_without_double_counting(self) -> None:
        first = render_pr_body(None, update("run-1", 0.1))
        second = render_pr_body(first, update("run-1", 0.4))

        self.assertIn("Total recorded cost: EUR 0.4000", second)
        self.assertEqual(second.count("feature-coder-cost-v1"), 1)

    def test_legacy_total_is_carried_forward_and_labelled_unmetered(self) -> None:
        legacy = "## Summary\n\nTotal cost: EUR 0.2500"

        body = render_pr_body(legacy, update("run-1", 0.1))

        self.assertIn("Total recorded cost: EUR 0.3500", body)
        self.assertIn("Pre-stability usage: unmetered", body)
        self.assertIn("legacy recorded total EUR 0.2500", body)


if __name__ == "__main__":
    unittest.main()
