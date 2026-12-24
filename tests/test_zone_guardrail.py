import unittest
from typing import Any
from unittest.mock import MagicMock

from feature_coder.zone_guardrail import ZoneGuardrail, _extract_write_paths


def _make_call(tool_id: str, arguments: dict[str, Any]) -> MagicMock:
    call = MagicMock()
    call.tool_id = tool_id
    call.arguments = arguments
    return call


class TestExtractWritePaths(unittest.TestCase):
    def test_write_file_tool(self) -> None:
        paths = _extract_write_paths(
            "file_system.write_file",
            {"path": "backend/src/main.rs", "content": "fn main() {}"},
        )
        self.assertEqual(paths, ["backend/src/main.rs"])

    def test_edit_tool(self) -> None:
        paths = _extract_write_paths(
            "file_system.edit",
            {"path": "backend/src/lib.rs", "old_string": "a", "new_string": "b"},
        )
        self.assertEqual(paths, ["backend/src/lib.rs"])

    def test_edit_tool_file_path_key(self) -> None:
        paths = _extract_write_paths(
            "file_system.edit",
            {"file_path": "backend/src/lib.rs"},
        )
        self.assertEqual(paths, ["backend/src/lib.rs"])

    def test_bash_with_redirect(self) -> None:
        paths = _extract_write_paths(
            "file_system.bash",
            {"command": "echo 'hello' > backend/src/new.rs"},
        )
        self.assertIn("backend/src/new.rs", paths)

    def test_bash_with_cat(self) -> None:
        paths = _extract_write_paths(
            "file_system.bash",
            {"command": "cat file.txt > backend/src/output.rs"},
        )
        self.assertIn("backend/src/output.rs", paths)

    def test_bash_read_only_no_paths(self) -> None:
        paths = _extract_write_paths(
            "file_system.bash",
            {"command": "cargo build"},
        )
        self.assertEqual(paths, [])

    def test_read_file_tool_no_paths(self) -> None:
        paths = _extract_write_paths(
            "file_system.read_file",
            {"path": "backend/src/main.rs"},
        )
        self.assertEqual(paths, [])

    def test_absolute_paths_extracted_but_filtered_later(self) -> None:
        paths = _extract_write_paths(
            "file_system.write_file",
            {"path": "/absolute/path.rs"},
        )
        self.assertEqual(paths, ["/absolute/path.rs"])


class TestZoneGuardrail(unittest.IsolatedAsyncioTestCase):
    async def test_allows_in_zone_write(self) -> None:
        guardrail = ZoneGuardrail(
            zone_patterns=("backend/src/**",),
            deny_patterns=("AGENTS.md",),
        )
        call = _make_call(
            "file_system.write_file",
            {"path": "backend/src/main.rs", "content": "ok"},
        )
        result = await guardrail.pre_tool_call(MagicMock(), call)
        self.assertIsNone(result)

    async def test_blocks_out_of_zone_write(self) -> None:
        guardrail = ZoneGuardrail(
            zone_patterns=("backend/src/**",),
            deny_patterns=(),
        )
        call = _make_call(
            "file_system.write_file",
            {"path": "frontend/src/app.ts", "content": "no"},
        )
        result = await guardrail.pre_tool_call(MagicMock(), call)
        self.assertIsNotNone(result)
        self.assertIn("outside all zones", str(result))

    async def test_blocks_deny_path(self) -> None:
        guardrail = ZoneGuardrail(
            zone_patterns=("**",),
            deny_patterns=("AGENTS.md", ".github/workflows/"),
        )
        call = _make_call(
            "file_system.write_file",
            {"path": "AGENTS.md", "content": "no"},
        )
        result = await guardrail.pre_tool_call(MagicMock(), call)
        self.assertIsNotNone(result)
        self.assertIn("deny", str(result).lower())

    async def test_blocks_deny_path_in_subdirectory(self) -> None:
        guardrail = ZoneGuardrail(
            zone_patterns=("**",),
            deny_patterns=(".github/workflows/",),
        )
        call = _make_call(
            "file_system.write_file",
            {"path": ".github/workflows/ci.yml", "content": "no"},
        )
        result = await guardrail.pre_tool_call(MagicMock(), call)
        self.assertIsNotNone(result)
        self.assertIn("deny", str(result).lower())

    async def test_allows_read_only_tools(self) -> None:
        guardrail = ZoneGuardrail(
            zone_patterns=("backend/src/**",),
            deny_patterns=("AGENTS.md",),
        )
        call = _make_call(
            "file_system.read_file",
            {"path": "frontend/src/app.ts"},
        )
        result = await guardrail.pre_tool_call(MagicMock(), call)
        self.assertIsNone(result)

    async def test_allows_bash_read_only(self) -> None:
        guardrail = ZoneGuardrail(
            zone_patterns=("backend/src/**",),
            deny_patterns=(),
        )
        call = _make_call(
            "file_system.bash",
            {"command": "cargo build"},
        )
        result = await guardrail.pre_tool_call(MagicMock(), call)
        self.assertIsNone(result)

    async def test_blocks_bash_write_out_of_zone(self) -> None:
        guardrail = ZoneGuardrail(
            zone_patterns=("backend/src/**",),
            deny_patterns=(),
        )
        call = _make_call(
            "file_system.bash",
            {"command": "echo 'hack' > frontend/src/evil.ts"},
        )
        result = await guardrail.pre_tool_call(MagicMock(), call)
        self.assertIsNotNone(result)
        self.assertIn("outside all zones", str(result))

    async def test_no_zone_patterns_allows_everything(self) -> None:
        guardrail = ZoneGuardrail(
            zone_patterns=(),
            deny_patterns=(),
        )
        call = _make_call(
            "file_system.write_file",
            {"path": "anywhere/file.ts", "content": "ok"},
        )
        result = await guardrail.pre_tool_call(MagicMock(), call)
        self.assertIsNone(result)

    async def test_absolute_path_skipped(self) -> None:
        guardrail = ZoneGuardrail(
            zone_patterns=("backend/src/**",),
            deny_patterns=(),
        )
        call = _make_call(
            "file_system.write_file",
            {"path": "/tmp/scratch.txt", "content": "ok"},
        )
        result = await guardrail.pre_tool_call(MagicMock(), call)
        self.assertIsNone(result)

    async def test_dot_dot_path_skipped(self) -> None:
        guardrail = ZoneGuardrail(
            zone_patterns=("backend/src/**",),
            deny_patterns=(),
        )
        call = _make_call(
            "file_system.write_file",
            {"path": "../outside.rs", "content": "ok"},
        )
        result = await guardrail.pre_tool_call(MagicMock(), call)
        self.assertIsNone(result)


if __name__ == "__main__":
    unittest.main()
