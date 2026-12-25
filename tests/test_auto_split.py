import unittest

from feature_coder.decisions import MAX_SPLIT_SUBTICKETS, apply_split
from feature_coder.models import SubTicket, Ticket
from feature_coder.workflows.feature_coder import _report_signals_too_large


def _make_ticket(
    tid: str,
    blocked_by: tuple[str, ...] = (),
    zone: str = "",
    scope: str = "backend/src/**",
) -> Ticket:
    return Ticket(
        id=tid,
        title=f"Ticket {tid}",
        scope=scope,
        blocked_by=blocked_by,
        checks=("backend",),
        done_when=f"Done when {tid}",
        zone=zone,
    )


def _make_sub(suffix: str, title: str = "") -> SubTicket:
    return SubTicket(
        suffix=suffix,
        title=title or f"Sub {suffix}",
        scope="backend/src/**",
        done_when=f"Done when sub {suffix}",
    )


class TestApplySplit(unittest.TestCase):
    def test_basic_split_replaces_ticket(self) -> None:
        tickets = [_make_ticket("T1"), _make_ticket("T2", ("T1",))]
        subs = [_make_sub("a"), _make_sub("b")]

        result, error = apply_split(tickets, "T1", subs, set())

        self.assertEqual(error, "")
        ids = [t.id for t in result]
        self.assertEqual(ids, ["T1a", "T1b", "T2"])

    def test_first_subticket_inherits_blocked_by(self) -> None:
        tickets = [_make_ticket("T1"), _make_ticket("T2", ("T1",)), _make_ticket("T3", ("T2",))]
        subs = [_make_sub("a"), _make_sub("b")]

        result, error = apply_split(tickets, "T2", subs, set())

        self.assertEqual(error, "")
        by_id = {t.id: t for t in result}
        self.assertEqual(by_id["T2a"].blocked_by, ("T1",))
        self.assertEqual(by_id["T2b"].blocked_by, ("T2a",))

    def test_dependents_rewired_to_last_subticket(self) -> None:
        tickets = [_make_ticket("T1"), _make_ticket("T2", ("T1",)), _make_ticket("T3", ("T2",))]
        subs = [_make_sub("a"), _make_sub("b"), _make_sub("c")]

        result, error = apply_split(tickets, "T2", subs, set())

        self.assertEqual(error, "")
        by_id = {t.id: t for t in result}
        self.assertEqual(by_id["T3"].blocked_by, ("T2c",))

    def test_subtickets_inherit_zone_and_checks(self) -> None:
        tickets = [_make_ticket("T1", zone="backend-feature")]
        subs = [_make_sub("a"), _make_sub("b")]

        result, error = apply_split(tickets, "T1", subs, set())

        self.assertEqual(error, "")
        for t in result:
            self.assertEqual(t.zone, "backend-feature")
            self.assertEqual(t.checks, ("backend",))

    def test_already_split_rejected(self) -> None:
        tickets = [_make_ticket("T1")]
        subs = [_make_sub("a")]

        result, error = apply_split(tickets, "T1", subs, {"T1"})

        self.assertNotEqual(error, "")
        self.assertIn("already split", error)
        self.assertEqual(result, tickets)

    def test_too_many_subtickets_rejected(self) -> None:
        tickets = [_make_ticket("T1")]
        subs = [_make_sub(s) for s in "abcdef"]

        result, error = apply_split(tickets, "T1", subs, set())

        self.assertNotEqual(error, "")
        self.assertIn("too many", error)

    def test_empty_subtickets_rejected(self) -> None:
        tickets = [_make_ticket("T1")]

        result, error = apply_split(tickets, "T1", [], set())

        self.assertNotEqual(error, "")
        self.assertIn("no sub-tickets", error)

    def test_unknown_ticket_rejected(self) -> None:
        tickets = [_make_ticket("T1")]
        subs = [_make_sub("a")]

        result, error = apply_split(tickets, "T99", subs, set())

        self.assertNotEqual(error, "")
        self.assertIn("not found", error)

    def test_duplicate_suffixes_rejected(self) -> None:
        tickets = [_make_ticket("T1")]
        subs = [_make_sub("a"), _make_sub("a")]

        result, error = apply_split(tickets, "T1", subs, set())

        self.assertNotEqual(error, "")
        self.assertIn("duplicate", error)

    def test_invalid_suffix_rejected(self) -> None:
        tickets = [_make_ticket("T1")]
        subs = [SubTicket(suffix="ab", title="x", scope="s", done_when="d")]

        result, error = apply_split(tickets, "T1", subs, set())

        self.assertNotEqual(error, "")
        self.assertIn("invalid suffix", error)

    def test_id_conflict_rejected(self) -> None:
        tickets = [_make_ticket("T1"), _make_ticket("T1a")]
        subs = [_make_sub("a")]

        result, error = apply_split(tickets, "T1", subs, set())

        self.assertNotEqual(error, "")
        self.assertIn("already exist", error)

    def test_max_subtickets_boundary(self) -> None:
        tickets = [_make_ticket("T1")]
        subs = [_make_sub(s) for s in "abc"][:MAX_SPLIT_SUBTICKETS]

        result, error = apply_split(tickets, "T1", subs, set())

        self.assertEqual(error, "")
        self.assertEqual(len(result), MAX_SPLIT_SUBTICKETS)

    def test_subticket_scope_override(self) -> None:
        tickets = [_make_ticket("T1", scope="backend/src/**")]
        subs = [
            SubTicket(suffix="a", title="A", scope="backend/src/domain/**", done_when="d1"),
            SubTicket(suffix="b", title="B", scope="", done_when="d2"),
        ]

        result, error = apply_split(tickets, "T1", subs, set())

        self.assertEqual(error, "")
        by_id = {t.id: t for t in result}
        self.assertEqual(by_id["T1a"].scope, "backend/src/domain/**")
        self.assertEqual(by_id["T1b"].scope, "backend/src/**")

    def test_subticket_requires_new_file(self) -> None:
        tickets = [_make_ticket("T1")]
        subs = [
            SubTicket(
                suffix="a",
                title="A",
                scope="s",
                done_when="d",
                requires_new_file=("backend/migrations/*.sql",),
            ),
        ]

        result, error = apply_split(tickets, "T1", subs, set())

        self.assertEqual(error, "")
        self.assertEqual(result[0].requires_new_file, ("backend/migrations/*.sql",))

    def test_no_dependents_unchanged(self) -> None:
        tickets = [_make_ticket("T1"), _make_ticket("T2")]
        subs = [_make_sub("a")]

        result, error = apply_split(tickets, "T1", subs, set())

        self.assertEqual(error, "")
        by_id = {t.id: t for t in result}
        self.assertEqual(by_id["T2"].blocked_by, ())


class TestReportSignalsTooLarge(unittest.TestCase):
    def test_iteration_limit_signal(self) -> None:
        self.assertTrue(_report_signals_too_large("ITERATION LIMIT: agent exhausted"))

    def test_too_much_work_signal(self) -> None:
        self.assertTrue(_report_signals_too_large("There is too much work remaining"))

    def test_too_large_signal(self) -> None:
        self.assertTrue(_report_signals_too_large("This ticket is too large for one session"))

    def test_normal_report_no_signal(self) -> None:
        self.assertFalse(_report_signals_too_large("Implemented the feature. All tests pass."))

    def test_empty_report_no_signal(self) -> None:
        self.assertFalse(_report_signals_too_large(""))

    def test_case_insensitive(self) -> None:
        self.assertTrue(_report_signals_too_large("TOO MUCH WORK REMAINING"))


if __name__ == "__main__":
    unittest.main()
