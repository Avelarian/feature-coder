import unittest
from typing import Any

from feature_coder.file_changes import (
    FileChangeValidationError,
    check_required_files,
    validate_file_changes,
)
from feature_coder.models import FileChange


class TestFileChangeValidation(unittest.TestCase):
    def test_accepts_create_modify_delete_and_unchanged_content(self) -> None:
        changes = [
            FileChange("backend/src/application/transaction_new.rs", ""),
            FileChange("backend/src/main.rs", "fn main() {}\n"),
            FileChange("backend/src/application/old.rs", None),
            FileChange("backend/tests/transactions.rs", "same content\n"),
        ]
        scope = (
            "backend/src/main.rs, backend/src/application/transaction*.rs, "
            "backend/src/application/old.rs, backend/tests/transactions*.rs"
        )

        result = validate_file_changes(changes, scope)
        self.assertEqual(result.changes, tuple(changes))
        self.assertEqual(result.scope_drift, ())

    def test_double_star_matches_zero_or_more_directories(self) -> None:
        changes = [
            FileChange("backend/src/lib.rs", "one"),
            FileChange("backend/src/adapters/http/transactions.rs", "two"),
            FileChange("frontend/src/app/auth/login.ts", "three"),
            FileChange("frontend/src/app/auth/nested/deep.ts", "four"),
        ]

        result = validate_file_changes(
            changes,
            "backend/src/**/*.rs, frontend/src/app/auth/**",
        )

        self.assertEqual(result.changes, tuple(changes))

    def test_single_star_does_not_cross_directory_boundaries(self) -> None:
        scope = "backend/src/*.rs"
        validate_file_changes([FileChange("backend/src/lib.rs", "ok")], scope)

        with self.assertRaisesRegex(FileChangeValidationError, "outside zone"):
            validate_file_changes(
                [FileChange("backend/src/nested/evil.rs", "no")],
                scope,
            )

    def test_exact_scope_accepts_a_file_or_directory_but_not_a_prefix_sibling(self) -> None:
        scope = "backend/src/main.rs, frontend/src/app/auth"
        changes = [
            FileChange("backend/src/main.rs", "fn main() {}"),
            FileChange("frontend/src/app/auth/login.ts", "login"),
        ]
        result = validate_file_changes(changes, scope)
        self.assertEqual(result.changes, tuple(changes))

        with self.assertRaisesRegex(FileChangeValidationError, "outside zone"):
            validate_file_changes(
                [FileChange("frontend/src/app/authz/login.ts", "no")],
                scope,
            )

    def test_bracketed_and_quoted_scope_patterns_are_supported(self) -> None:
        changes = [FileChange("backend/tests/transactions.rs", "test")]
        scope = "[backend/src/main.rs, 'backend/tests/transactions*.rs']"

        result = validate_file_changes(changes, scope)
        self.assertEqual(result.changes, tuple(changes))

    def test_rejects_traversal_absolute_and_ambiguous_paths(self) -> None:
        paths = [
            "../outside.rs",
            "backend/../../outside.rs",
            "/absolute.rs",
            "C:/outside.rs",
            "backend\\..\\outside.rs",
            "backend//file.rs",
            "./file.rs",
            "backend/./file.rs",
            "backend/",
        ]

        for path in paths:
            with self.subTest(path=path):
                with self.assertRaises(FileChangeValidationError):
                    validate_file_changes([FileChange(path, "content")], "**")

    def test_rejects_protected_paths(self) -> None:
        paths = [
            "AGENTS.md",
            "GLOSSARY.md",
            "docs/adr/0005-example.md",
            ".agents/skills/example/SKILL.md",
            ".github/workflows/ci.yml",
            ".gitlab-ci.yml",
            ".circleci/config.yml",
        ]

        for path in paths:
            with self.subTest(path=path):
                with self.assertRaisesRegex(FileChangeValidationError, "protected"):
                    validate_file_changes([FileChange(path, "content")], "**")

    def test_protected_file_name_does_not_block_a_longer_sibling_name(self) -> None:
        change = FileChange("AGENTS.md.example", "text")
        result = validate_file_changes([change], "**")
        self.assertEqual(result.changes, (change,))

    def test_rejects_out_of_scope_write(self) -> None:
        with self.assertRaisesRegex(FileChangeValidationError, "outside zone"):
            validate_file_changes(
                [FileChange("backend/src/secret.rs", "secret")],
                "backend/src/main.rs, backend/tests/transactions*.rs",
            )

    def test_rejects_binary_and_non_utf8_content(self) -> None:
        values: list[Any] = ["abc\x00def", b"\xff\x00", "\udcff", "escape\x1b"]

        for value in values:
            with self.subTest(value=repr(value)):
                with self.assertRaisesRegex(FileChangeValidationError, "UTF-8 text"):
                    validate_file_changes(
                        [FileChange("backend/src/main.rs", value)],
                        "backend/src/main.rs",
                    )

    def test_rejects_duplicate_paths(self) -> None:
        changes = [
            FileChange("backend/src/main.rs", "one"),
            FileChange("backend/src/main.rs", "two"),
        ]

        with self.assertRaisesRegex(FileChangeValidationError, "duplicate"):
            validate_file_changes(changes, "backend/src/main.rs")

    def test_empty_change_set_is_allowed_but_empty_scope_is_not(self) -> None:
        result = validate_file_changes([], "backend/**")
        self.assertEqual(result.changes, ())
        with self.assertRaisesRegex(FileChangeValidationError, "scope is empty"):
            validate_file_changes([], "")


class TestZoneBasedValidation(unittest.TestCase):
    """Tests for zone-based validation with advisory scope."""

    def test_in_zone_write_outside_scope_is_accepted_as_drift(self) -> None:
        changes = [
            FileChange("backend/src/adapters/http/categories.rs", "new"),
            FileChange("backend/src/adapters/memory.rs", "modified"),
        ]
        zone_patterns = ("backend/src/**", "backend/tests/**")
        scope = "backend/src/adapters/http/**"

        result = validate_file_changes(
            changes,
            scope,
            zone_patterns=zone_patterns,
        )

        self.assertEqual(result.changes, tuple(changes))
        self.assertEqual(result.scope_drift, ("backend/src/adapters/memory.rs",))

    def test_out_of_zone_write_is_blocked(self) -> None:
        changes = [FileChange("frontend/src/app.ts", "no")]
        zone_patterns = ("backend/src/**", "backend/tests/**")

        with self.assertRaisesRegex(FileChangeValidationError, "outside zone"):
            validate_file_changes(
                changes,
                "backend/src/**",
                zone_patterns=zone_patterns,
            )

    def test_deny_patterns_blocked_even_in_zone(self) -> None:
        changes = [FileChange("backend/src/AGENTS.md", "no")]
        zone_patterns = ("backend/src/**",)
        deny_patterns = ("**/AGENTS.md", ".github/workflows/")

        with self.assertRaisesRegex(FileChangeValidationError, "protected"):
            validate_file_changes(
                changes,
                "backend/src/**",
                zone_patterns=zone_patterns,
                deny_patterns=deny_patterns,
            )

    def test_deny_root_level_file(self) -> None:
        changes = [FileChange("AGENTS.md", "no")]
        zone_patterns = ("**",)
        deny_patterns = ("AGENTS.md",)

        with self.assertRaisesRegex(FileChangeValidationError, "protected"):
            validate_file_changes(
                changes,
                "**",
                zone_patterns=zone_patterns,
                deny_patterns=deny_patterns,
            )

    def test_no_drift_when_all_files_in_scope(self) -> None:
        changes = [
            FileChange("backend/src/adapters/http/categories.rs", "new"),
            FileChange("backend/src/adapters/http/mod.rs", "modified"),
        ]
        zone_patterns = ("backend/src/**",)
        scope = "backend/src/adapters/http/**"

        result = validate_file_changes(
            changes,
            scope,
            zone_patterns=zone_patterns,
        )

        self.assertEqual(result.scope_drift, ())

    def test_backward_compat_no_zone_patterns_treats_scope_as_zone(self) -> None:
        changes = [FileChange("backend/src/main.rs", "ok")]
        result = validate_file_changes(changes, "backend/src/main.rs")
        self.assertEqual(result.changes, tuple(changes))
        self.assertEqual(result.scope_drift, ())

    def test_backward_compat_out_of_scope_still_blocked(self) -> None:
        with self.assertRaisesRegex(FileChangeValidationError, "outside zone"):
            validate_file_changes(
                [FileChange("frontend/src/app.ts", "no")],
                "backend/src/**",
            )


class TestCheckRequiredFiles(unittest.TestCase):
    def test_all_required_files_present(self) -> None:
        changes = [
            FileChange("backend/migrations/001_init.sql", "CREATE TABLE..."),
            FileChange("backend/src/main.rs", "fn main() {}"),
        ]
        missing = check_required_files(changes, ("backend/migrations/*.sql",))
        self.assertEqual(missing, ())

    def test_missing_required_file(self) -> None:
        changes = [
            FileChange("backend/src/main.rs", "fn main() {}"),
        ]
        missing = check_required_files(changes, ("backend/migrations/*.sql",))
        self.assertEqual(missing, ("backend/migrations/*.sql",))

    def test_no_requirements(self) -> None:
        changes = [FileChange("backend/src/main.rs", "fn main() {}")]
        missing = check_required_files(changes, ())
        self.assertEqual(missing, ())

    def test_deleted_file_does_not_count(self) -> None:
        changes = [
            FileChange("backend/migrations/001_init.sql", None),
        ]
        missing = check_required_files(changes, ("backend/migrations/*.sql",))
        self.assertEqual(missing, ("backend/migrations/*.sql",))

    def test_multiple_requirements_partial_match(self) -> None:
        changes = [
            FileChange("backend/migrations/001_init.sql", "SQL"),
            FileChange("backend/src/main.rs", "fn main() {}"),
        ]
        missing = check_required_files(
            changes,
            ("backend/migrations/*.sql", "backend/src/new_module.rs"),
        )
        self.assertEqual(missing, ("backend/src/new_module.rs",))


if __name__ == "__main__":
    unittest.main()
