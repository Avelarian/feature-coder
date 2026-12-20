import unittest
from typing import Any

from feature_coder.file_changes import FileChangeValidationError, validate_file_changes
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

        self.assertEqual(validate_file_changes(changes, scope), tuple(changes))

    def test_double_star_matches_zero_or_more_directories(self) -> None:
        changes = [
            FileChange("backend/src/lib.rs", "one"),
            FileChange("backend/src/adapters/http/transactions.rs", "two"),
            FileChange("frontend/src/app/auth/login.ts", "three"),
            FileChange("frontend/src/app/auth/nested/deep.ts", "four"),
        ]

        validated = validate_file_changes(
            changes,
            "backend/src/**/*.rs, frontend/src/app/auth/**",
        )

        self.assertEqual(validated, tuple(changes))

    def test_single_star_does_not_cross_directory_boundaries(self) -> None:
        scope = "backend/src/*.rs"
        validate_file_changes([FileChange("backend/src/lib.rs", "ok")], scope)

        with self.assertRaisesRegex(FileChangeValidationError, "outside ticket scope"):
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
        self.assertEqual(validate_file_changes(changes, scope), tuple(changes))

        with self.assertRaisesRegex(FileChangeValidationError, "outside ticket scope"):
            validate_file_changes(
                [FileChange("frontend/src/app/authz/login.ts", "no")],
                scope,
            )

    def test_bracketed_and_quoted_scope_patterns_are_supported(self) -> None:
        changes = [FileChange("backend/tests/transactions.rs", "test")]
        scope = "[backend/src/main.rs, 'backend/tests/transactions*.rs']"

        self.assertEqual(validate_file_changes(changes, scope), tuple(changes))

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
        self.assertEqual(validate_file_changes([change], "**"), (change,))

    def test_rejects_out_of_scope_write(self) -> None:
        with self.assertRaisesRegex(FileChangeValidationError, "outside ticket scope"):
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
        self.assertEqual(validate_file_changes([], "backend/**"), ())
        with self.assertRaisesRegex(FileChangeValidationError, "scope is empty"):
            validate_file_changes([], "")


if __name__ == "__main__":
    unittest.main()
