"""Tests for deterministic diff policy checks."""

from __future__ import annotations

import unittest

from feature_coder.diff_policy import check_diff_policy
from feature_coder.models import FileChange


class TestDiffPolicy(unittest.TestCase):
    def test_clean_diff_passes(self) -> None:
        changes = [
            FileChange(path="backend/src/domain/category.rs", content="pub struct Category {}"),
            FileChange(path="backend/src/main.rs", content="fn main() {}"),
        ]
        result = check_diff_policy(changes)
        self.assertTrue(result.ok)
        self.assertEqual(result.violations, ())

    def test_test_file_deletion_blocked(self) -> None:
        changes = [
            FileChange(path="backend/tests/category_test.rs", content=None),
        ]
        result = check_diff_policy(changes)
        self.assertFalse(result.ok)
        self.assertEqual(len(result.violations), 1)
        self.assertEqual(result.violations[0].check, "test_integrity")
        self.assertIn("deleted", result.violations[0].message)

    def test_non_test_file_deletion_allowed(self) -> None:
        changes = [
            FileChange(path="backend/src/old_module.rs", content=None),
        ]
        result = check_diff_policy(changes)
        self.assertTrue(result.ok)

    def test_skip_marker_in_test_blocked(self) -> None:
        changes = [
            FileChange(
                path="backend/tests/category_test.rs",
                content="#[test]\n#[ignore]\nfn test_category() {}",
            ),
        ]
        result = check_diff_policy(changes)
        self.assertFalse(result.ok)
        self.assertEqual(result.violations[0].check, "test_integrity")
        self.assertIn("skip marker", result.violations[0].message)

    def test_skip_marker_in_non_test_allowed(self) -> None:
        changes = [
            FileChange(
                path="backend/src/module.rs",
                content="#[allow(dead_code)]\nfn helper() {}",
            ),
        ]
        result = check_diff_policy(changes)
        self.assertTrue(result.ok)

    def test_pytest_skip_in_test_blocked(self) -> None:
        changes = [
            FileChange(
                path="tests/test_category.py",
                content="@pytest.mark.skip\ndef test_category(): pass",
            ),
        ]
        result = check_diff_policy(changes)
        self.assertFalse(result.ok)
        self.assertEqual(result.violations[0].check, "test_integrity")

    def test_non_ascii_blocked(self) -> None:
        changes = [
            FileChange(
                path="backend/src/domain/category.rs",
                content="// Category name: Caf\u00e9",
            ),
        ]
        result = check_diff_policy(changes)
        self.assertFalse(result.ok)
        self.assertEqual(result.violations[0].check, "non_ascii")

    def test_non_ascii_allowed_in_i18n_path(self) -> None:
        changes = [
            FileChange(
                path="frontend/src/i18n/fr.json",
                content='{" greeting": "Bonjour \u00e0 tous"}',
            ),
        ]
        result = check_diff_policy(changes, allow_non_ascii_paths=("frontend/src/i18n/",))
        self.assertTrue(result.ok)

    def test_non_ascii_blocked_without_allowlist(self) -> None:
        changes = [
            FileChange(
                path="frontend/src/i18n/fr.json",
                content='{"greeting": "Bonjour \u00e0 tous"}',
            ),
        ]
        result = check_diff_policy(changes)
        self.assertFalse(result.ok)
        self.assertEqual(result.violations[0].check, "non_ascii")

    def test_base64_blob_blocked(self) -> None:
        # Base64 with + and / characters to match the pattern
        long_base64 = "Ab3+" * 60 + "x/y="  # 244 chars with +, /, =
        changes = [
            FileChange(
                path="backend/src/config.rs",
                content=f'const KEY: &str = "{long_base64}";',
            ),
        ]
        result = check_diff_policy(changes)
        self.assertFalse(result.ok)
        self.assertEqual(result.violations[0].check, "blob")
        self.assertIn("base64", result.violations[0].message)

    def test_hex_blob_blocked(self) -> None:
        long_hex = "a1b2c3" * 50  # 300 hex chars
        changes = [
            FileChange(
                path="backend/src/config.rs",
                content=f'const HASH: &str = "{long_hex}";',
            ),
        ]
        result = check_diff_policy(changes)
        self.assertFalse(result.ok)
        self.assertEqual(result.violations[0].check, "blob")
        self.assertIn("hex", result.violations[0].message)

    def test_short_base64_allowed(self) -> None:
        changes = [
            FileChange(
                path="backend/src/config.rs",
                content='const KEY: &str = "short123";',
            ),
        ]
        result = check_diff_policy(changes)
        self.assertTrue(result.ok)

    def test_minified_line_blocked(self) -> None:
        long_line = "x" * 600
        changes = [
            FileChange(
                path="frontend/src/app.js",
                content=long_line,
            ),
        ]
        result = check_diff_policy(changes)
        self.assertFalse(result.ok)
        self.assertEqual(result.violations[0].check, "minified")

    def test_normal_line_length_allowed(self) -> None:
        changes = [
            FileChange(
                path="backend/src/main.rs",
                content='fn main() {\n    println!("hello");\n}',
            ),
        ]
        result = check_diff_policy(changes)
        self.assertTrue(result.ok)

    def test_multiple_violations(self) -> None:
        changes = [
            FileChange(path="backend/tests/old_test.rs", content=None),
            FileChange(path="backend/src/bad.rs", content="// Caf\u00e9\n" + "x" * 600),
        ]
        result = check_diff_policy(changes)
        self.assertFalse(result.ok)
        self.assertGreaterEqual(len(result.violations), 2)

    def test_empty_changes_pass(self) -> None:
        result = check_diff_policy([])
        self.assertTrue(result.ok)


if __name__ == "__main__":
    unittest.main()
