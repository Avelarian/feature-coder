"""Tool result truncation hook: keep verbose tool output out of the agent's context.

A post_tool_call hook replaces oversized text content blocks with a head + tail
preview and a marker. The full output is saved to a file in the sandbox
(best-effort) so the agent can still read it with grep/read_file when needed.
Error results get a higher threshold because failure details matter for fix mode.
"""

from __future__ import annotations

import base64
import logging
import re
from typing import Any

from mistralai import agents
from mistralai.agents import hook as agent_hook
from pydantic import PrivateAttr

logger = logging.getLogger(__name__)

DEFAULT_MAX_CHARS = 3000
DEFAULT_ERROR_MAX_CHARS = 8000
DEFAULT_SAVE_DIR = "/tmp/fc-truncated"


def truncate_text(text: str, max_chars: int, full_path: str | None) -> str:
    """Keep head + tail of text with a truncation marker in between."""
    truncated = len(text) - max_chars
    if full_path is not None:
        marker = f"\n[... {truncated} chars truncated; full output at {full_path} ...]\n"
    else:
        marker = f"\n[... {truncated} chars truncated ...]\n"
    head_chars = max(0, (max_chars - len(marker)) // 2)
    tail_chars = max(0, max_chars - len(marker) - head_chars)
    if tail_chars > 0:
        return text[:head_chars] + marker + text[-tail_chars:]
    return text[:head_chars] + marker


class ToolResultTruncationHook(agents.Hook):
    """Truncate oversized tool result text blocks before they reach the model."""

    _max_chars: int = PrivateAttr()
    _error_max_chars: int = PrivateAttr()
    _save_dir: str = PrivateAttr()
    _counter: int = PrivateAttr(default=0)

    def __init__(
        self,
        *,
        max_chars: int = DEFAULT_MAX_CHARS,
        error_max_chars: int = DEFAULT_ERROR_MAX_CHARS,
        save_dir: str = DEFAULT_SAVE_DIR,
        **data: Any,
    ) -> None:
        super().__init__(**data)
        self._max_chars = max_chars
        self._error_max_chars = error_max_chars
        self._save_dir = save_dir

    async def post_tool_call(
        self,
        ctx: agents.HookCallbackContext,
        call: agent_hook.PostToolCall,
    ) -> agent_hook.PostToolCallHookContinue | None:
        try:
            return await self._truncate(ctx, call)
        except Exception:
            logger.warning("tool result truncation failed; passing output through", exc_info=True)
            return None

    async def _truncate(
        self,
        ctx: agents.HookCallbackContext,
        call: agent_hook.PostToolCall,
    ) -> agent_hook.PostToolCallHookContinue | None:
        result = call.tool_result
        if result is None:
            return None
        threshold = self._error_max_chars if result.is_error else self._max_chars
        new_content: list[Any] = []
        changed = False
        for block in result.content:
            text = getattr(block, "text", None)
            if isinstance(text, str) and len(text) > threshold and hasattr(block, "model_copy"):
                changed = True
                full_path = await self._save_full(ctx, call.tool_name, text)
                new_content.append(
                    block.model_copy(update={"text": truncate_text(text, threshold, full_path)})
                )
            else:
                new_content.append(block)
        if not changed:
            return None
        return agent_hook.PostToolCallHookContinue(
            tool_result=agents.ToolResult(
                content=new_content,
                structured_content=result.structured_content,
                is_error=result.is_error,
                meta=result.meta,
            )
        )

    async def _save_full(
        self, ctx: agents.HookCallbackContext, tool_name: str, text: str
    ) -> str | None:
        """Save the full output to a sandbox file, best-effort."""
        sandbox = getattr(ctx, "sandbox", None)
        if sandbox is None:
            return None
        try:
            self._counter += 1
            safe_name = re.sub(r"[^A-Za-z0-9_.-]", "-", tool_name)
            path = f"{self._save_dir}/{self._counter:04d}-{safe_name}.log"
            encoded = base64.b64encode(text.encode("utf-8")).decode("ascii")
            command = f"mkdir -p {self._save_dir} && echo {encoded} | base64 -d > {path}"
            exec_result = await sandbox.execute(command)
            if getattr(exec_result, "exit_code", 1) != 0:
                return None
            return path
        except Exception:
            logger.warning("failed to save full tool output to sandbox", exc_info=True)
            return None
