"""Tests for sandbox diff extraction: parsing git status, reading files, error cases."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock

from feature_coder.models import FileChange
from feature_coder.sandbox_diff import (
    SandboxDiffExtractor,
    SandboxDiffExtractorHook,
    _parse_git_status_z,
)


class TestParseGitStatusZ(unittest.TestCase):
    def test_untracked_file(self) -> None:
        result = _parse_git_status_z(b"?? new_file.rs\x00")
        self.assertEqual(result, [("created", "new_file.rs", None)])

    def test_modified_file(self) -> None:
        result = _parse_git_status_z(b" M modified.rs\x00")
        self.assertEqual(result, [("modified", "modified.rs", None)])

    def test_deleted_file(self) -> None:
        result = _parse_git_status_z(b" D deleted.rs\x00")
        self.assertEqual(result, [("deleted", "deleted.rs", None)])

    def test_staged_modified(self) -> None:
        result = _parse_git_status_z(b"M  staged.rs\x00")
        self.assertEqual(result, [("modified", "staged.rs", None)])

    def test_staged_added(self) -> None:
        result = _parse_git_status_z(b"A  added.rs\x00")
        self.assertEqual(result, [("created", "added.rs", None)])

    def test_staged_deleted(self) -> None:
        result = _parse_git_status_z(b"D  deleted.rs\x00")
        self.assertEqual(result, [("deleted", "deleted.rs", None)])

    def test_multiple_files(self) -> None:
        raw = b"?? a.rs\x00 M b.rs\x00 D c.rs\x00"
        result = _parse_git_status_z(raw)
        self.assertEqual(
            result,
            [
                ("created", "a.rs", None),
                ("modified", "b.rs", None),
                ("deleted", "c.rs", None),
            ],
        )

    def test_rename(self) -> None:
        raw = b"R  old.rs\x00new.rs\x00"
        result = _parse_git_status_z(raw)
        self.assertEqual(result, [("renamed", "new.rs", "old.rs")])

    def test_rename_with_modification(self) -> None:
        raw = b"RM old.rs\x00new.rs\x00"
        result = _parse_git_status_z(raw)
        self.assertEqual(result, [("renamed", "new.rs", "old.rs")])

    def test_empty_output(self) -> None:
        result = _parse_git_status_z(b"")
        self.assertEqual(result, [])

    def test_path_with_spaces(self) -> None:
        result = _parse_git_status_z(b"?? my file.rs\x00")
        self.assertEqual(result, [("created", "my file.rs", None)])

    def test_ignored_entries(self) -> None:
        raw = b"?? a.rs\x00!! ignored.rs\x00"
        result = _parse_git_status_z(raw)
        self.assertEqual(result, [("created", "a.rs", None)])


class TestSandboxDiffExtractor(unittest.TestCase):
    def test_initial_state(self) -> None:
        ext = SandboxDiffExtractor()
        self.assertEqual(ext.changes, [])
        self.assertIsNone(ext.error)
        self.assertFalse(ext.extracted)

    def test_record_success(self) -> None:
        ext = SandboxDiffExtractor()
        changes = [FileChange(path="a.rs", content="hello")]
        ext.record(changes)
        self.assertEqual(ext.changes, changes)
        self.assertTrue(ext.extracted)
        self.assertIsNone(ext.error)

    def test_record_error(self) -> None:
        ext = SandboxDiffExtractor()
        ext.record_error("git failed")
        self.assertEqual(ext.error, "git failed")
        self.assertTrue(ext.extracted)


class TestSandboxDiffExtractorHook(unittest.IsolatedAsyncioTestCase):
    def _make_ctx(self, git_output: bytes, files: dict[str, bytes]) -> MagicMock:
        ctx = MagicMock()
        ctx.sandbox = MagicMock()
        workspace = "/workspace/fambank"

        async def fake_execute(command: str, **kwargs: object) -> MagicMock:
            result = MagicMock()
            result.exit_code = 0
            result.stdout = git_output.decode("utf-8", errors="replace")
            result.stderr = ""
            return result

        async def fake_read_file(path: str, *, max_bytes: int = 1024 * 1024) -> bytes:
            # Strip workspace prefix — read_file now receives full paths
            relative = path.removeprefix(f"{workspace}/")
            if relative not in files:
                raise FileNotFoundError(path)
            return files[relative]

        ctx.sandbox.execute = AsyncMock(side_effect=fake_execute)
        ctx.sandbox.read_file = AsyncMock(side_effect=fake_read_file)
        return ctx

    async def test_read_file_receives_full_path(self) -> None:
        """Verify read_file is called with the full workspace path, not relative."""
        ext = SandboxDiffExtractor()
        hook = SandboxDiffExtractorHook(ext)
        ctx = self._make_ctx(b"?? new.rs\x00", {"new.rs": b"content"})
        await hook.post_agent_turn(ctx, MagicMock())

        call_args = ctx.sandbox.read_file.call_args
        called_path = call_args.args[0] if call_args.args else call_args.kwargs.get("path", "")
        self.assertEqual(called_path, "/workspace/fambank/new.rs")

        # FileChange.path should still be relative
        self.assertEqual(ext.changes[0].path, "new.rs")

    async def test_extracts_created_file(self) -> None:
        ext = SandboxDiffExtractor()
        hook = SandboxDiffExtractorHook(ext)
        ctx = self._make_ctx(b"?? new.rs\x00", {"new.rs": b"fn main() {}"})
        await hook.post_agent_turn(ctx, MagicMock())
        self.assertTrue(ext.extracted)
        self.assertIsNone(ext.error)
        self.assertEqual(len(ext.changes), 1)
        self.assertEqual(ext.changes[0].path, "new.rs")
        self.assertEqual(ext.changes[0].content, "fn main() {}")

    async def test_status_command_expands_untracked_directories(self) -> None:
        """Regression: git status without -uall reports new directories as a
        single '?? dir/' entry, and read_file on it fails with
        IsADirectoryError — wasting a whole agent run on infra retry."""
        from feature_coder.sandbox_diff import _GIT_STATUS_CMD

        self.assertIn("-uall", _GIT_STATUS_CMD)

    async def test_extracts_files_inside_new_directory(self) -> None:
        """With -uall, files inside a brand-new directory are listed
        individually and extracted (production incident: frontend
        src/app/categories/ creation)."""
        ext = SandboxDiffExtractor()
        hook = SandboxDiffExtractorHook(ext)
        git_output = (
            b"?? frontend/src/app/categories/categories.ts\x00"
            b"?? frontend/src/app/categories/categories.html\x00"
            b"?? frontend/src/app/categories/category.service.ts\x00"
        )
        files = {
            "frontend/src/app/categories/categories.ts": b"// component",
            "frontend/src/app/categories/categories.html": b"<div></div>",
            "frontend/src/app/categories/category.service.ts": b"// service",
        }
        ctx = self._make_ctx(git_output, files)
        await hook.post_agent_turn(ctx, MagicMock())
        self.assertTrue(ext.extracted)
        self.assertIsNone(ext.error)
        self.assertEqual(len(ext.changes), 3)
        paths = {c.path for c in ext.changes}
        self.assertIn("frontend/src/app/categories/categories.ts", paths)
        self.assertIn("frontend/src/app/categories/category.service.ts", paths)

    async def test_extracts_modified_file(self) -> None:
        ext = SandboxDiffExtractor()
        hook = SandboxDiffExtractorHook(ext)
        ctx = self._make_ctx(b" M mod.rs\x00", {"mod.rs": b"// updated"})
        await hook.post_agent_turn(ctx, MagicMock())
        self.assertEqual(len(ext.changes), 1)
        self.assertEqual(ext.changes[0].path, "mod.rs")
        self.assertEqual(ext.changes[0].content, "// updated")

    async def test_extracts_deleted_file(self) -> None:
        ext = SandboxDiffExtractor()
        hook = SandboxDiffExtractorHook(ext)
        ctx = self._make_ctx(b" D gone.rs\x00", {})
        await hook.post_agent_turn(ctx, MagicMock())
        self.assertEqual(len(ext.changes), 1)
        self.assertEqual(ext.changes[0].path, "gone.rs")
        self.assertIsNone(ext.changes[0].content)

    async def test_extracts_rename(self) -> None:
        ext = SandboxDiffExtractor()
        hook = SandboxDiffExtractorHook(ext)
        ctx = self._make_ctx(b"R  old.rs\x00new.rs\x00", {"new.rs": b"content"})
        await hook.post_agent_turn(ctx, MagicMock())
        self.assertEqual(len(ext.changes), 2)
        paths = {c.path for c in ext.changes}
        self.assertIn("old.rs", paths)
        self.assertIn("new.rs", paths)
        old = next(c for c in ext.changes if c.path == "old.rs")
        new = next(c for c in ext.changes if c.path == "new.rs")
        self.assertIsNone(old.content)
        self.assertEqual(new.content, "content")

    async def test_binary_file_fails_loudly(self) -> None:
        ext = SandboxDiffExtractor()
        hook = SandboxDiffExtractorHook(ext)
        ctx = self._make_ctx(b"?? bin.rs\x00", {"bin.rs": b"\x80\x81\x82\xff"})
        await hook.post_agent_turn(ctx, MagicMock())
        self.assertTrue(ext.extracted)
        error = ext.error
        self.assertIsNotNone(error)
        assert error is not None
        self.assertIn("binary", error.lower())
        self.assertIn("bin.rs", error)

    async def test_git_command_fails(self) -> None:
        ext = SandboxDiffExtractor()
        hook = SandboxDiffExtractorHook(ext)
        ctx = MagicMock()
        ctx.sandbox = MagicMock()

        async def fake_execute(command: str, **kwargs: object) -> MagicMock:
            result = MagicMock()
            result.exit_code = 1
            result.stdout = ""
            result.stderr = "fatal: not a git repository"
            return result

        ctx.sandbox.execute = AsyncMock(side_effect=fake_execute)
        ctx.sandbox.read_file = AsyncMock()
        await hook.post_agent_turn(ctx, MagicMock())
        self.assertTrue(ext.extracted)
        error = ext.error
        self.assertIsNotNone(error)
        assert error is not None
        self.assertIn("git status", error.lower())

    async def test_read_file_missing(self) -> None:
        ext = SandboxDiffExtractor()
        hook = SandboxDiffExtractorHook(ext)
        ctx = self._make_ctx(b"?? ghost.rs\x00", {})
        await hook.post_agent_turn(ctx, MagicMock())
        self.assertTrue(ext.extracted)
        error = ext.error
        self.assertIsNotNone(error)
        assert error is not None
        self.assertIn("ghost.rs", error)

    async def test_empty_diff(self) -> None:
        ext = SandboxDiffExtractor()
        hook = SandboxDiffExtractorHook(ext)
        ctx = self._make_ctx(b"", {})
        await hook.post_agent_turn(ctx, MagicMock())
        self.assertTrue(ext.extracted)
        self.assertIsNone(ext.error)
        self.assertEqual(ext.changes, [])

    async def test_multiple_files(self) -> None:
        ext = SandboxDiffExtractor()
        hook = SandboxDiffExtractorHook(ext)
        ctx = self._make_ctx(
            b"?? a.rs\x00 M b.rs\x00 D c.rs\x00",
            {"a.rs": b"aaa", "b.rs": b"bbb"},
        )
        await hook.post_agent_turn(ctx, MagicMock())
        self.assertIsNone(ext.error)
        self.assertEqual(len(ext.changes), 3)

    async def test_returns_none_to_continue(self) -> None:
        ext = SandboxDiffExtractor()
        hook = SandboxDiffExtractorHook(ext)
        ctx = self._make_ctx(b"", {})
        await hook.post_agent_turn(ctx, MagicMock())
        self.assertTrue(ext.extracted)

    async def test_workspace_cwd(self) -> None:
        ext = SandboxDiffExtractor()
        hook = SandboxDiffExtractorHook(ext, workspace="/workspace/fambank")
        ctx = self._make_ctx(b"", {})
        await hook.post_agent_turn(ctx, MagicMock())
        call_kwargs = ctx.sandbox.execute.call_args
        self.assertEqual(call_kwargs.kwargs.get("cwd"), "/workspace/fambank")


if __name__ == "__main__":
    unittest.main()
