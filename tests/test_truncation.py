import unittest
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from mistralai import agents

from feature_coder.truncation import (
    ToolResultTruncationHook,
    truncate_text,
)


def _make_call(text: str, *, is_error: bool = False, tool_name: str = "file_system.bash") -> Any:
    call = MagicMock()
    call.tool_name = tool_name
    call.tool_result = agents.ToolResult(
        content=[agents.TextContentBlock(text=text)],
        is_error=is_error,
    )
    return call


def _make_ctx() -> Any:
    ctx = MagicMock()
    ctx.sandbox = None
    return ctx


class TestTruncateText(unittest.TestCase):
    def test_long_text_keeps_head_and_tail(self) -> None:
        text = "A" * 5000 + "MIDDLE" + "Z" * 5000
        result = truncate_text(text, 1000, None)
        self.assertTrue(result.startswith("A" * 100))
        self.assertTrue(result.endswith("Z" * 100))
        self.assertIn("chars truncated", result)
        self.assertNotIn("MIDDLE", result)

    def test_marker_includes_path_when_given(self) -> None:
        text = "y" * 5000
        result = truncate_text(text, 1000, "/tmp/fc-truncated/0001-bash.log")
        self.assertIn("/tmp/fc-truncated/0001-bash.log", result)

    def test_marker_omits_path_when_none(self) -> None:
        text = "y" * 5000
        result = truncate_text(text, 1000, None)
        self.assertNotIn("full output at", result)


class TestToolResultTruncationHook(unittest.IsolatedAsyncioTestCase):
    async def test_short_result_passes_through(self) -> None:
        hook = ToolResultTruncationHook(max_chars=3000)
        call = _make_call("short output")
        result = await hook.post_tool_call(_make_ctx(), call)
        self.assertIsNone(result)

    async def test_long_result_is_truncated(self) -> None:
        hook = ToolResultTruncationHook(max_chars=1000)
        call = _make_call("x" * 5000)
        result = await hook.post_tool_call(_make_ctx(), call)
        self.assertIsNotNone(result)
        assert result is not None
        new_text = result.tool_result.content[0].text
        self.assertLess(len(new_text), 2000)
        self.assertIn("chars truncated", new_text)

    async def test_error_result_uses_higher_threshold(self) -> None:
        hook = ToolResultTruncationHook(max_chars=100, error_max_chars=10000)
        call = _make_call("e" * 5000, is_error=True)
        result = await hook.post_tool_call(_make_ctx(), call)
        self.assertIsNone(result)

    async def test_error_result_truncated_above_error_threshold(self) -> None:
        hook = ToolResultTruncationHook(max_chars=100, error_max_chars=1000)
        call = _make_call("e" * 5000, is_error=True)
        result = await hook.post_tool_call(_make_ctx(), call)
        self.assertIsNotNone(result)
        assert result is not None
        self.assertTrue(result.tool_result.is_error)

    async def test_non_text_blocks_pass_through(self) -> None:
        hook = ToolResultTruncationHook(max_chars=100)
        call = MagicMock()
        image_block = agents.ImageContentBlock(uri="https://example.com/x.png")
        call.tool_result = agents.ToolResult(content=[image_block])
        result = await hook.post_tool_call(_make_ctx(), call)
        self.assertIsNone(result)

    async def test_full_output_saved_to_sandbox(self) -> None:
        hook = ToolResultTruncationHook(max_chars=100)
        ctx = MagicMock()
        ctx.sandbox = MagicMock()
        ctx.sandbox.execute = AsyncMock(return_value=MagicMock(exit_code=0))
        call = _make_call("x" * 5000)
        result = await hook.post_tool_call(ctx, call)
        self.assertIsNotNone(result)
        assert result is not None
        new_text = result.tool_result.content[0].text
        self.assertIn("/tmp/fc-truncated/0001-file_system.bash.log", new_text)
        ctx.sandbox.execute.assert_awaited_once()

    async def test_save_failure_degrades_to_marker_without_path(self) -> None:
        hook = ToolResultTruncationHook(max_chars=100)
        ctx = MagicMock()
        ctx.sandbox = MagicMock()
        ctx.sandbox.execute = AsyncMock(side_effect=RuntimeError("sandbox gone"))
        call = _make_call("x" * 5000)
        result = await hook.post_tool_call(ctx, call)
        self.assertIsNotNone(result)
        assert result is not None
        new_text = result.tool_result.content[0].text
        self.assertIn("chars truncated", new_text)
        self.assertNotIn("full output at", new_text)

    async def test_hook_error_fails_open(self) -> None:
        hook = ToolResultTruncationHook(max_chars=100)
        call = MagicMock()
        call.tool_result = MagicMock()
        call.tool_result.content = [MagicMock(text="x" * 5000)]
        call.tool_result.is_error = False
        type(call.tool_result.content[0]).model_copy = None
        result = await hook.post_tool_call(_make_ctx(), call)
        self.assertIsNone(result)


if __name__ == "__main__":
    unittest.main()
