"""Zone guardrail: block file writes outside zones and in deny paths at tool-call time.

Uses the Agents SDK guardrails mechanism (pre_tool_call). When a write is blocked,
the model receives the reason as the tool result and can adjust immediately,
instead of failing 30 minutes later at diff extraction.

This is fail-fast, not the only control. Post-hoc validate_file_changes still runs
as a second layer (catches indirect writes via bash, etc).
"""

from __future__ import annotations

import re
from typing import Any

from mistralai import agents
from mistralai.agents import hook as agent_hook

from .file_changes import _matches_scope

# Tools that write files directly
_WRITE_TOOLS = frozenset(
    {
        "file_system.write_file",
        "file_system.edit",
    }
)

# Bash commands that can write files — extract path arguments
_BASH_WRITE_PATTERNS = (
    re.compile(r"\b(?:cat|cp|mv|tee|dd)\b[^|;&]*?\b([a-zA-Z0-9_./-]+\.[a-zA-Z0-9]+)"),
    re.compile(r"\b(?:mkdir|touch|rm)\b\s+([a-zA-Z0-9_./-]+)"),
    re.compile(r">\s*([a-zA-Z0-9_./-]+)"),
    re.compile(r"\b(?:sed|awk|perl|python3?)\b[^|;&]*?\b([a-zA-Z0-9_./-]+\.[a-zA-Z0-9]+)"),
)

# Patterns that look like repo-relative file paths
_PATH_LIKE = re.compile(r"^[a-zA-Z0-9_][a-zA-Z0-9_./-]*\.[a-zA-Z0-9]+$")


def _extract_write_paths(tool_id: str, arguments: dict[str, Any]) -> list[str]:
    """Extract repo-relative file paths that a tool call would write to."""
    paths: list[str] = []

    if tool_id in _WRITE_TOOLS:
        for key in ("path", "file_path", "file", "name"):
            val = arguments.get(key)
            if isinstance(val, str) and val:
                paths.append(val)
                break

    elif tool_id == "file_system.bash":
        command = arguments.get("command", "")
        if isinstance(command, str):
            for pattern in _BASH_WRITE_PATTERNS:
                for match in pattern.finditer(command):
                    candidate = match.group(1)
                    if _PATH_LIKE.match(candidate) and not candidate.startswith("/"):
                        paths.append(candidate)

    return paths


def _is_relative_repo_path(path: str) -> bool:
    """Check if a path looks like a repo-relative path (not absolute, not home-relative)."""
    if not path or path.startswith("/") or path.startswith("~"):
        return False
    if ".." in path.split("/"):
        return False
    return True


class ZoneGuardrail(agents.Hook):
    """Guardrail that blocks file writes outside zones and in deny paths.

    Added to the coder agent's guardrails= parameter. Runs before any hook or tool.
    Returns agents.skip(reason) to block — the model sees the reason as the tool result.
    """

    zone_patterns: tuple[str, ...] = ()
    deny_patterns: tuple[str, ...] = ()

    def __init__(
        self,
        *,
        zone_patterns: tuple[str, ...] = (),
        deny_patterns: tuple[str, ...] = (),
        **data: Any,
    ) -> None:
        super().__init__(
            zone_patterns=zone_patterns,
            deny_patterns=deny_patterns,
            **data,
        )

    async def pre_tool_call(
        self,
        ctx: agents.HookCallbackContext,
        call: agent_hook.PreToolCall,
    ) -> Any:
        del ctx
        paths = _extract_write_paths(call.tool_id, call.arguments)
        for raw_path in paths:
            path = raw_path.strip()
            if not _is_relative_repo_path(path):
                continue

            for deny in self.deny_patterns:
                if _matches_scope(path, deny):
                    return agents.skip(
                        f"path denied: {path} matches deny pattern {deny!r}. "
                        "This path is protected and cannot be modified."
                    )

            if self.zone_patterns:
                in_any_zone = any(_matches_scope(path, pattern) for pattern in self.zone_patterns)
                if not in_any_zone:
                    zone_list = ", ".join(self.zone_patterns)
                    return agents.skip(
                        f"path denied: {path} is outside all zones. Allowed zones: {zone_list}"
                    )

        return None
