"""Sandbox diff extraction: read file changes from the coder agent's sandbox.

The coder agent edits files in place using its file_system tools. After the agent
turn, a post_agent_turn hook runs git status and reads each changed file directly
from the sandbox via ctx.sandbox. This avoids passing file contents through the
LLM's structured output, which was too large for big tickets.
"""

from __future__ import annotations

from typing import Any

from mistralai import agents
from pydantic import PrivateAttr

from .models import FileChange

_GIT_STATUS_CMD = "git status --porcelain -z -uall"
_DEFAULT_WORKSPACE = "/workspace/fambank"
_MAX_FILE_BYTES = 10 * 1024 * 1024


def _parse_git_status_z(raw: bytes) -> list[tuple[str, str, str | None]]:
    """Parse `git status --porcelain -z` output.

    Returns a list of (kind, path, old_path) tuples where kind is one of
    "created", "modified", "deleted", "renamed". For renames, old_path is set.
    """
    entries: list[tuple[str, str, str | None]] = []
    fields = raw.split(b"\x00")
    i = 0
    while i < len(fields):
        field = fields[i]
        i += 1
        if not field:
            continue
        if len(field) < 4:
            continue
        status = field[:2].decode("ascii", errors="replace")
        path = field[3:].decode("utf-8", errors="replace")
        if status == "!!":
            continue
        x, y = status[0], status[1]
        if x == "R" or y == "R":
            if i < len(fields) and fields[i]:
                old_path = path
                path = fields[i].decode("utf-8", errors="replace")
                i += 1
                entries.append(("renamed", path, old_path))
            else:
                entries.append(("renamed", path, None))
            continue
        if x == "C" or y == "C":
            if i < len(fields) and fields[i]:
                old_path = path
                path = fields[i].decode("utf-8", errors="replace")
                i += 1
                entries.append(("created", path, old_path))
            else:
                entries.append(("created", path, None))
            continue
        if x == "?" or x == "A":
            entries.append(("created", path, None))
        elif x == "D" or y == "D":
            entries.append(("deleted", path, None))
        elif x == "M" or y == "M" or x == "T" or y == "T":
            entries.append(("modified", path, None))
    return entries


class SandboxDiffExtractor:
    """Shared state between the extraction hook and the activity caller."""

    def __init__(self) -> None:
        self.changes: list[FileChange] = []
        self.error: str | None = None
        self.extracted: bool = False

    def record(self, changes: list[FileChange]) -> None:
        self.changes = changes
        self.error = None
        self.extracted = True

    def record_error(self, error: str) -> None:
        self.changes = []
        self.error = error
        self.extracted = True


class SandboxDiffExtractorHook(agents.Hook):
    """Extract file changes from the sandbox after the agent turn.

    Runs `git status --porcelain -z` in the workspace, then reads each changed
    file via ctx.sandbox.read_file(). Results are stored in the shared extractor.
    """

    _extractor: SandboxDiffExtractor = PrivateAttr()
    _workspace: str = PrivateAttr()

    def __init__(
        self,
        extractor: SandboxDiffExtractor,
        *,
        workspace: str = _DEFAULT_WORKSPACE,
        **data: Any,
    ) -> None:
        super().__init__(**data)
        self._extractor = extractor
        self._workspace = workspace

    async def post_agent_turn(
        self,
        ctx: agents.HookCallbackContext,
        result: Any,
    ) -> None:
        del result
        try:
            changes = await self._extract(ctx)
            self._extractor.record(changes)
        except Exception as error:
            self._extractor.record_error(f"sandbox diff extraction failed: {error}")

    async def _extract(self, ctx: agents.HookCallbackContext) -> list[FileChange]:
        sandbox = ctx.sandbox
        git_result = await sandbox.execute(_GIT_STATUS_CMD, cwd=self._workspace)
        if git_result.exit_code != 0:
            raise RuntimeError(
                f"git status exited {git_result.exit_code}: {git_result.stderr.strip()[:300]}"
            )
        raw = git_result.stdout.encode("utf-8", errors="replace")
        entries = _parse_git_status_z(raw)
        changes: list[FileChange] = []
        for kind, path, old_path in entries:
            # git status returns paths relative to cwd (self._workspace).
            # sandbox.read_file() resolves relative paths against the sandbox
            # workspace root (/workspace), NOT the cwd. So we must pass the
            # full absolute path to read_file, while keeping the relative
            # path in FileChange for scope validation.
            full_path = f"{self._workspace}/{path}"
            if kind == "renamed" and old_path is not None:
                changes.append(FileChange(path=old_path, content=None))
                content = await self._read_text(sandbox, full_path, path)
                changes.append(FileChange(path=path, content=content))
            elif kind == "deleted":
                changes.append(FileChange(path=path, content=None))
            else:
                content = await self._read_text(sandbox, full_path, path)
                changes.append(FileChange(path=path, content=content))
        return changes

    async def _read_text(self, sandbox: Any, full_path: str, relative_path: str) -> str:
        try:
            data: bytes = await sandbox.read_file(full_path, max_bytes=_MAX_FILE_BYTES)
        except FileNotFoundError as error:
            raise RuntimeError(
                f"file not found in sandbox: {full_path} (relative: {relative_path})"
            ) from error
        try:
            return str(data.decode("utf-8"))
        except UnicodeDecodeError as error:
            raise RuntimeError(f"binary file (not UTF-8): {relative_path}") from error
