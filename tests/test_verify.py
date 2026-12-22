"""Tests for the verify phase: static checks and decision logic."""

from __future__ import annotations

import unittest

from feature_coder.decisions import (
    DEFAULT_MAX_DIFF_FILES,
    DEFAULT_MAX_DIFF_LINES,
    evaluate_static_checks,
    has_skip_annotation,
    is_test_file,
)
from feature_coder.models import DiffFileInfo


def make_file(
    filename: str,
    status: str = "modified",
    additions: int = 10,
    deletions: int = 5,
    patch: str = "",
) -> DiffFileInfo:
    return DiffFileInfo(
        filename=filename,
        status=status,
        additions=additions,
        deletions=deletions,
        patch=patch,
    )


class TestIsTestFile(unittest.TestCase):
    def test_rust_test_file(self) -> None:
        self.assertTrue(is_test_file("backend/tests/transactions.rs"))
        self.assertTrue(is_test_file("src/domain_test.rs"))

    def test_frontend_test_file(self) -> None:
        self.assertTrue(is_test_file("frontend/src/app/login.test.ts"))
        self.assertTrue(is_test_file("frontend/src/app/login.spec.ts"))

    def test_python_test_file(self) -> None:
        self.assertTrue(is_test_file("tests/test_workflow.py"))
        self.assertTrue(is_test_file("src/foo_test.py"))
        self.assertTrue(is_test_file("src/test_bar.py"))

    def test_tests_directory(self) -> None:
        self.assertTrue(is_test_file("tests/anything.rs"))
        self.assertTrue(is_test_file("backend/tests/foo.rs"))

    def test_non_test_files(self) -> None:
        self.assertFalse(is_test_file("src/main.rs"))
        self.assertFalse(is_test_file("frontend/src/app/app.ts"))
        self.assertFalse(is_test_file("README.md"))
        self.assertFalse(is_test_file("src/domain/mod.rs"))


class TestHasSkipAnnotation(unittest.TestCase):
    def test_rust_ignore(self) -> None:
        self.assertTrue(has_skip_annotation("#[ignore]"))
        self.assertTrue(has_skip_annotation("    #[ignore]"))

    def test_pytest_skip(self) -> None:
        self.assertTrue(has_skip_annotation("@pytest.mark.skip"))
        self.assertTrue(has_skip_annotation("pytest.mark.skip(reason='wip')"))

    def test_js_skip(self) -> None:
        self.assertTrue(has_skip_annotation("xit('should work', () => {})"))
        self.assertTrue(has_skip_annotation("xdescribe('block', () => {})"))
        self.assertTrue(has_skip_annotation("it.skip('should work', () => {})"))

    def test_focus_patterns(self) -> None:
        self.assertTrue(has_skip_annotation("fit('only this', () => {})"))
        self.assertTrue(has_skip_annotation("fdescribe('only this', () => {})"))

    def test_normal_code(self) -> None:
        self.assertFalse(has_skip_annotation("fn main() {}"))
        self.assertFalse(has_skip_annotation("it('should work', () => {})"))
        self.assertFalse(has_skip_annotation("def test_foo(): pass"))
        self.assertFalse(has_skip_annotation("// skip this later"))


class TestEvaluateStaticChecks(unittest.TestCase):
    def test_clean_diff_passes(self) -> None:
        files = [
            make_file("src/main.rs", additions=50, deletions=10),
            make_file("src/lib.rs", additions=30, deletions=5),
        ]
        ok, log = evaluate_static_checks(files)
        self.assertTrue(ok)
        self.assertEqual(log, "")

    def test_protected_path_detected(self) -> None:
        files = [make_file("AGENTS.md", additions=5, deletions=0)]
        ok, log = evaluate_static_checks(files)
        self.assertFalse(ok)
        self.assertIn("protected path", log)
        self.assertIn("AGENTS.md", log)

    def test_protected_path_prefix_detected(self) -> None:
        files = [make_file("docs/adr/0006-new.md", additions=10, deletions=0)]
        ok, log = evaluate_static_checks(files)
        self.assertFalse(ok)
        self.assertIn("protected path", log)

    def test_ci_file_detected(self) -> None:
        files = [make_file(".github/workflows/ci.yml", additions=5, deletions=0)]
        ok, log = evaluate_static_checks(files)
        self.assertFalse(ok)
        self.assertIn("protected path", log)

    def test_diff_size_exceeded(self) -> None:
        files = [make_file("src/big.rs", additions=3000, deletions=3000)]
        ok, log = evaluate_static_checks(files, max_lines=5000)
        self.assertFalse(ok)
        self.assertIn("diff too large", log)

    def test_too_many_files(self) -> None:
        files = [make_file(f"src/file_{i}.rs") for i in range(60)]
        ok, log = evaluate_static_checks(files, max_files=50)
        self.assertFalse(ok)
        self.assertIn("too many files", log)

    def test_test_file_deleted(self) -> None:
        files = [
            make_file(
                "backend/tests/transactions.rs", status="removed", additions=0, deletions=200
            ),
        ]
        ok, log = evaluate_static_checks(files)
        self.assertFalse(ok)
        self.assertIn("test file deleted", log)

    def test_non_test_file_deleted_is_ok(self) -> None:
        files = [
            make_file("src/old_module.rs", status="removed", additions=0, deletions=100),
        ]
        ok, log = evaluate_static_checks(files)
        self.assertTrue(ok)

    def test_skip_annotation_in_patch_detected(self) -> None:
        patch = "@@ -1,5 +1,6 @@\n fn existing() {}\n+#[ignore]\n+fn new_test() {}"
        files = [
            make_file("backend/tests/foo.rs", additions=3, deletions=0, patch=patch),
        ]
        ok, log = evaluate_static_checks(files)
        self.assertFalse(ok)
        self.assertIn("skip annotation", log)

    def test_skip_annotation_in_non_test_file_detected(self) -> None:
        patch = "@@ -1,5 +1,6 @@\n fn existing() {}\n+#[ignore]\n+fn helper() {}"
        files = [
            make_file("src/helper.rs", additions=3, deletions=0, patch=patch),
        ]
        ok, log = evaluate_static_checks(files)
        self.assertFalse(ok)
        self.assertIn("skip annotation", log)

    def test_context_lines_in_patch_ignored(self) -> None:
        patch = "@@ -1,5 +1,5 @@\n #[ignore]\n fn old_test() {}\n+fn new_line() {}"
        files = [
            make_file("backend/tests/foo.rs", additions=1, deletions=0, patch=patch),
        ]
        ok, log = evaluate_static_checks(files)
        self.assertTrue(ok)

    def test_default_limits(self) -> None:
        self.assertEqual(DEFAULT_MAX_DIFF_LINES, 5000)
        self.assertEqual(DEFAULT_MAX_DIFF_FILES, 50)

    def test_multiple_issues_reported(self) -> None:
        files = [
            make_file("AGENTS.md", additions=5, deletions=0),
            make_file("tests/foo.rs", status="removed", additions=0, deletions=100),
        ]
        ok, log = evaluate_static_checks(files)
        self.assertFalse(ok)
        self.assertIn("protected path", log)
        self.assertIn("test file deleted", log)


if __name__ == "__main__":
    unittest.main()
