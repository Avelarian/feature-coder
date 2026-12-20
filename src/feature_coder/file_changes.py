"""Pure validation for structured, UTF-8 file changes."""

from __future__ import annotations

from collections.abc import Sequence
from fnmatch import fnmatchcase
from pathlib import PureWindowsPath

from .constants import PROTECTED_PATHS
from .models import FileChange


class FileChangeValidationError(ValueError):
    pass


def _validate_path(path: str) -> str:
    if not isinstance(path, str) or not path:
        raise FileChangeValidationError("file path must be a non-empty string")
    if "\\" in path:
        raise FileChangeValidationError(f"{path}: backslashes are not allowed")
    if path.startswith("/") or PureWindowsPath(path).drive:
        raise FileChangeValidationError(f"{path}: path must be repository-relative")
    if any(part in ("", ".", "..") for part in path.split("/")):
        raise FileChangeValidationError(f"{path}: path contains an invalid segment")
    try:
        path.encode("utf-8")
    except UnicodeEncodeError as error:
        raise FileChangeValidationError(f"{path!r}: path is not valid UTF-8") from error
    return path


def _scope_patterns(scope: str) -> tuple[str, ...]:
    raw = scope.strip()
    if raw.startswith("[") and raw.endswith("]"):
        raw = raw[1:-1]
    if raw in ("", "none", "-"):
        raise FileChangeValidationError("ticket scope is empty")
    patterns = tuple(part.strip().strip("'\"") for part in raw.split(",") if part.strip())
    if not patterns:
        raise FileChangeValidationError("ticket scope is empty")
    for pattern in patterns:
        _pattern_parts(pattern)
    return patterns


def _pattern_parts(pattern: str) -> tuple[tuple[str, ...], bool]:
    if not pattern or "\\" in pattern:
        raise FileChangeValidationError(f"invalid scope pattern: {pattern!r}")
    if pattern.startswith("/") or PureWindowsPath(pattern).drive:
        raise FileChangeValidationError(f"scope pattern must be repository-relative: {pattern}")
    directory = pattern.endswith("/")
    stripped = pattern[:-1] if directory else pattern
    parts = tuple(stripped.split("/"))
    if any(part in ("", ".", "..") for part in parts):
        raise FileChangeValidationError(f"invalid scope pattern: {pattern}")
    try:
        pattern.encode("utf-8")
    except UnicodeEncodeError as error:
        raise FileChangeValidationError(f"scope pattern is not valid UTF-8: {pattern!r}") from error
    return parts, directory


def _match_parts(pattern: tuple[str, ...], path: tuple[str, ...]) -> bool:
    if not pattern:
        return not path
    head, rest = pattern[0], pattern[1:]
    if head == "**":
        return any(_match_parts(rest, path[index:]) for index in range(len(path) + 1))
    if not path or not fnmatchcase(path[0], head):
        return False
    return _match_parts(rest, path[1:])


def _matches_scope(path: str, pattern: str) -> bool:
    parts, directory = _pattern_parts(pattern)
    path_parts = tuple(path.split("/"))
    if not any(character in pattern for character in "*?["):
        prefix = "/".join(parts)
        if directory:
            return path.startswith(f"{prefix}/")
        return path == prefix or path.startswith(f"{prefix}/")
    if directory:
        parts = (*parts, "**")
    return _match_parts(parts, path_parts)


def _is_protected(path: str) -> bool:
    for protected in PROTECTED_PATHS:
        if protected.endswith("/"):
            if path.startswith(protected):
                return True
        elif path == protected:
            return True
    return False


def _validate_content(path: str, content: str | None) -> None:
    if content is None:
        return
    if not isinstance(content, str):
        raise FileChangeValidationError(f"{path}: binary content is not UTF-8 text")
    try:
        content.encode("utf-8")
    except UnicodeEncodeError as error:
        raise FileChangeValidationError(f"{path}: content is not valid UTF-8 text") from error
    if any(
        (ord(character) < 32 and character not in "\t\n\r") or ord(character) == 127
        for character in content
    ):
        raise FileChangeValidationError(f"{path}: binary control characters are not UTF-8 text")


def validate_file_changes(changes: Sequence[FileChange], scope: str) -> tuple[FileChange, ...]:
    """Return validated changes or raise before any caller performs I/O."""
    patterns = _scope_patterns(scope)
    validated: list[FileChange] = []
    seen: set[str] = set()
    for change in changes:
        path = _validate_path(change.path)
        if path in seen:
            raise FileChangeValidationError(f"{path}: duplicate path")
        seen.add(path)
        _validate_content(path, change.content)
        if _is_protected(path):
            raise FileChangeValidationError(f"{path}: protected path")
        if not any(_matches_scope(path, pattern) for pattern in patterns):
            raise FileChangeValidationError(f"{path}: outside ticket scope")
        validated.append(FileChange(path, change.content))
    return tuple(validated)
