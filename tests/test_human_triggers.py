"""Tests for deterministic human-trigger rules."""

from __future__ import annotations

import unittest

from feature_coder.human_triggers import check_human_triggers
from feature_coder.models import FileChange


class TestHumanTriggers(unittest.TestCase):
    def test_clean_diff_no_triggers(self) -> None:
        changes = [
            FileChange(path="backend/src/domain/category.rs", content="pub struct Category {}"),
        ]
        result = check_human_triggers(changes)
        self.assertFalse(result.triggered)
        self.assertEqual(result.triggers, ())

    def test_cargo_toml_triggers(self) -> None:
        changes = [
            FileChange(path="backend/Cargo.toml", content='[package]\nname = "test"'),
        ]
        result = check_human_triggers(changes)
        self.assertTrue(result.triggered)
        self.assertIn("dependency_manifest:backend/Cargo.toml", result.triggers)

    def test_cargo_lock_triggers(self) -> None:
        changes = [
            FileChange(path="Cargo.lock", content="# lock file"),
        ]
        result = check_human_triggers(changes)
        self.assertTrue(result.triggered)
        self.assertIn("dependency_manifest:Cargo.lock", result.triggers)

    def test_package_json_triggers(self) -> None:
        changes = [
            FileChange(path="frontend/package.json", content="{}"),
        ]
        result = check_human_triggers(changes)
        self.assertTrue(result.triggered)
        self.assertIn("dependency_manifest:frontend/package.json", result.triggers)

    def test_package_lock_triggers(self) -> None:
        changes = [
            FileChange(path="frontend/package-lock.json", content="{}"),
        ]
        result = check_human_triggers(changes)
        self.assertTrue(result.triggered)

    def test_ci_workflow_triggers(self) -> None:
        changes = [
            FileChange(path=".github/workflows/ci.yml", content="name: CI"),
        ]
        result = check_human_triggers(changes)
        self.assertTrue(result.triggered)
        self.assertIn("ci_config:.github/workflows/ci.yml", result.triggers)

    def test_dockerfile_triggers(self) -> None:
        changes = [
            FileChange(path="Dockerfile", content="FROM rust:1"),
        ]
        result = check_human_triggers(changes)
        self.assertTrue(result.triggered)
        self.assertIn("ci_config:Dockerfile", result.triggers)

    def test_terraform_triggers(self) -> None:
        changes = [
            FileChange(path="infra/main.tf", content='resource "aws_instance" {}'),
        ]
        result = check_human_triggers(changes)
        self.assertTrue(result.triggered)
        self.assertIn("ci_config:infra/main.tf", result.triggers)

    def test_drop_table_in_migration_triggers(self) -> None:
        changes = [
            FileChange(
                path="backend/migrations/003_drop_old.sql",
                content="DROP TABLE old_table;",
            ),
        ]
        result = check_human_triggers(changes)
        self.assertTrue(result.triggered)
        self.assertIn("destructive_migration:backend/migrations/003_drop_old.sql", result.triggers)

    def test_truncate_in_migration_triggers(self) -> None:
        changes = [
            FileChange(
                path="backend/migrations/003_truncate.sql",
                content="TRUNCATE TABLE transactions;",
            ),
        ]
        result = check_human_triggers(changes)
        self.assertTrue(result.triggered)
        self.assertIn("destructive_migration:backend/migrations/003_truncate.sql", result.triggers)

    def test_alter_drop_column_triggers(self) -> None:
        changes = [
            FileChange(
                path="backend/migrations/003_alter.sql",
                content="ALTER TABLE transactions DROP COLUMN old_field;",
            ),
        ]
        result = check_human_triggers(changes)
        self.assertTrue(result.triggered)

    def test_alter_column_type_triggers(self) -> None:
        changes = [
            FileChange(
                path="backend/migrations/003_alter.sql",
                content="ALTER TABLE transactions ALTER COLUMN amount TYPE NUMERIC(20,4);",
            ),
        ]
        result = check_human_triggers(changes)
        self.assertTrue(result.triggered)

    def test_safe_migration_no_trigger(self) -> None:
        changes = [
            FileChange(
                path="backend/migrations/003_add_column.sql",
                content="ALTER TABLE transactions ADD COLUMN category_id UUID;",
            ),
        ]
        result = check_human_triggers(changes)
        self.assertFalse(result.triggered)

    def test_drop_in_non_migration_no_trigger(self) -> None:
        changes = [
            FileChange(
                path="backend/src/domain/old.rs",
                content="// DROP TABLE is mentioned in a comment",
            ),
        ]
        result = check_human_triggers(changes)
        self.assertFalse(result.triggered)

    def test_multiple_triggers(self) -> None:
        changes = [
            FileChange(path="backend/Cargo.toml", content="[package]"),
            FileChange(path=".github/workflows/ci.yml", content="name: CI"),
            FileChange(path="backend/migrations/003.sql", content="DROP TABLE x;"),
        ]
        result = check_human_triggers(changes)
        self.assertTrue(result.triggered)
        self.assertEqual(len(result.triggers), 3)

    def test_duplicate_triggers_deduplicated(self) -> None:
        changes = [
            FileChange(path="backend/Cargo.toml", content="[package]"),
            FileChange(path="backend/Cargo.toml", content="[dependencies]"),
        ]
        result = check_human_triggers(changes)
        self.assertTrue(result.triggered)
        self.assertEqual(len(result.triggers), 1)

    def test_empty_changes_no_triggers(self) -> None:
        result = check_human_triggers([])
        self.assertFalse(result.triggered)


if __name__ == "__main__":
    unittest.main()
