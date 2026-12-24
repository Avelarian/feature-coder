import unittest

from feature_coder.parsing import (
    ParseError,
    parse_front_matter,
    parse_spec,
    parse_tickets,
    render_tickets_md,
)

SPEC_MD = """---
spec_id: "001"
title: "Family bank core"
status: "draft"
---

# Body

Some functional text.
"""

TICKETS_MD = """---
spec_id: "001"
---

# Tickets

## T1: Domain types

- scope: src/domain only
- blocked_by: []

## T2: Postgres repo

- scope: src/repo only
- blocked_by: [T1]

## T3: JWT gateway

- scope: src/auth only
- blocked_by: T1, T2
"""


class TestFrontMatter(unittest.TestCase):
    def test_parses_kv_and_body(self) -> None:
        meta, body = parse_front_matter(SPEC_MD)
        self.assertEqual(meta["spec_id"], "001")
        self.assertEqual(meta["title"], "Family bank core")
        self.assertIn("Some functional text.", body)

    def test_missing_block_raises(self) -> None:
        with self.assertRaises(ParseError):
            parse_front_matter("no front matter here")

    def test_bad_line_raises(self) -> None:
        with self.assertRaises(ParseError):
            parse_front_matter("---\nnot a kv line\n---\nbody")


class TestParseSpec(unittest.TestCase):
    def test_valid_spec(self) -> None:
        spec = parse_spec(SPEC_MD)
        self.assertEqual(spec.spec_id, "001")
        self.assertEqual(spec.title, "Family bank core")
        self.assertEqual(spec.status, "draft")

    def test_missing_required_key_raises(self) -> None:
        with self.assertRaises(ParseError):
            parse_spec('---\nspec_id: "001"\n---\nbody')


class TestParseTickets(unittest.TestCase):
    def test_parses_tickets_with_deps(self) -> None:
        tickets = parse_tickets(TICKETS_MD)
        self.assertEqual([t.id for t in tickets], ["T1", "T2", "T3"])
        self.assertEqual(tickets[1].blocked_by, ("T1",))
        self.assertEqual(tickets[2].blocked_by, ("T1", "T2"))
        self.assertEqual(tickets[0].scope, "src/domain only")

    def test_roundtrip_render(self) -> None:
        tickets = parse_tickets(TICKETS_MD)
        again = parse_tickets(render_tickets_md("001", tickets))
        self.assertEqual(tickets, again)

    def test_checks_field_without_dash(self) -> None:
        text = TICKETS_MD.replace(
            "- blocked_by: [T1]\n", "- blocked_by: [T1]\nchecks: [frontend]\n"
        )
        tickets = parse_tickets(text)
        self.assertEqual(tickets[1].checks, ("frontend",))

    def test_optional_checks_roundtrip(self) -> None:
        text = TICKETS_MD.replace(
            "- blocked_by: [T1]\n", "- blocked_by: [T1]\n- checks: [backend, frontend]\n"
        ).replace("- blocked_by: T1, T2\n", "- blocked_by: T1, T2\n- checks: []\n")
        tickets = parse_tickets(text)
        self.assertIsNone(tickets[0].checks)
        self.assertEqual(tickets[1].checks, ("backend", "frontend"))
        self.assertEqual(tickets[2].checks, ())
        self.assertEqual(parse_tickets(render_tickets_md("001", tickets)), tickets)

    def test_scope_globs_and_done_when_roundtrip(self) -> None:
        scope = "backend/src/adapters/http/transactions*.rs, backend/tests/transactions*.rs"
        done_when = "Authenticated callers receive 201 and invalid JWTs receive 401."
        text = TICKETS_MD.replace("src/repo only", scope).replace(
            "- blocked_by: [T1]\n",
            f"- blocked_by: [T1]\n- done_when: {done_when}\n",
        )

        tickets = parse_tickets(text)

        self.assertEqual(tickets[1].scope, scope)
        self.assertEqual(tickets[1].done_when, done_when)
        self.assertEqual(tickets[0].done_when, "")
        self.assertEqual(parse_tickets(render_tickets_md("001", tickets)), tickets)

    def test_no_sections_raises(self) -> None:
        with self.assertRaises(ParseError):
            parse_tickets('---\nspec_id: "001"\n---\n\n# nothing\n')

    def test_unknown_dependency_raises(self) -> None:
        bad = TICKETS_MD.replace("blocked_by: [T1]", "blocked_by: [T99]")
        with self.assertRaises(ParseError):
            parse_tickets(bad)

    def test_missing_scope_raises(self) -> None:
        bad = TICKETS_MD.replace("- scope: src/domain only\n", "")
        with self.assertRaises(ParseError):
            parse_tickets(bad)

    def test_duplicate_ids_raise(self) -> None:
        bad = TICKETS_MD + "\n## T1: again\n\n- scope: x\n- blocked_by: []\n"
        with self.assertRaises(ParseError):
            parse_tickets(bad)

    def test_zone_field_parsed(self) -> None:
        text = TICKETS_MD.replace(
            "- blocked_by: [T1]\n",
            "- blocked_by: [T1]\n- zone: backend-api\n",
        )
        tickets = parse_tickets(text)
        self.assertEqual(tickets[1].zone, "backend-api")
        self.assertEqual(tickets[0].zone, "")

    def test_zone_roundtrip(self) -> None:
        text = TICKETS_MD.replace(
            "- blocked_by: [T1]\n",
            "- blocked_by: [T1]\n- zone: backend-feature\n",
        )
        tickets = parse_tickets(text)
        self.assertEqual(parse_tickets(render_tickets_md("001", tickets)), tickets)

    def test_requires_new_file_parsed(self) -> None:
        text = TICKETS_MD.replace(
            "- blocked_by: [T1]\n",
            "- blocked_by: [T1]\n- requires_new_file: [backend/migrations/*.sql]\n",
        )
        tickets = parse_tickets(text)
        self.assertEqual(tickets[1].requires_new_file, ("backend/migrations/*.sql",))
        self.assertEqual(tickets[0].requires_new_file, ())

    def test_requires_new_file_roundtrip(self) -> None:
        new_files = "backend/migrations/*.sql, backend/src/new.rs"
        text = TICKETS_MD.replace(
            "- blocked_by: [T1]\n",
            f"- blocked_by: [T1]\n- requires_new_file: [{new_files}]\n",
        )
        tickets = parse_tickets(text)
        self.assertEqual(parse_tickets(render_tickets_md("001", tickets)), tickets)

    def test_zone_and_requires_new_file_combined(self) -> None:
        fields = "- zone: backend-api\n- requires_new_file: [backend/migrations/*.sql]\n"
        text = TICKETS_MD.replace(
            "- blocked_by: [T1]\n",
            f"- blocked_by: [T1]\n{fields}",
        )
        tickets = parse_tickets(text)
        self.assertEqual(tickets[1].zone, "backend-api")
        self.assertEqual(tickets[1].requires_new_file, ("backend/migrations/*.sql",))
        self.assertEqual(parse_tickets(render_tickets_md("001", tickets)), tickets)


if __name__ == "__main__":
    unittest.main()


class TestSuggestedBreakdown(unittest.TestCase):
    def test_extracts_all_numbered_items(self) -> None:
        from feature_coder.activities.spec import _suggested_breakdown
        from feature_coder.parsing import parse_spec

        spec = parse_spec(SPEC_MD)
        body = spec.body + (
            "\n## Suggested ticket breakdown (small, sequential)\n\n"
            "1. Domain types + unit tests.\n"
            "2. Postgres repository layer.\n"
            "3. JWT auth gateway.\n"
            "4. POST /transactions.\n"
            "5. GET /transactions.\n"
            "6. Angular login page.\n"
            "7. Angular transactions page (list + create).\n"
        )
        tickets = _suggested_breakdown(body)
        self.assertEqual([t.id for t in tickets], [f"T{i}" for i in range(1, 8)])
        self.assertEqual(tickets[1].blocked_by, ("T1",))
        self.assertEqual(tickets[0].blocked_by, ())
