"""Pure validation for structured, UTF-8 file changes.

Two-level validation:
1. Deny paths — always blocking (protected paths, CI, secrets)
2. Zone membership — blocking (write outside every zone is rejected)
3. Ticket scope — advisory (in-zone writes outside scope are accepted as "scope drift")
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import PureWindowsPath

from .constants import PROTECTED_PATHS
from .models import FileChange


class FileChangeValidationError(ValueError):
    pass


@dataclass(frozen=True)
class ValidationResult:
    """Result of validating file changes against zones and advisory scope."""

    changes: tuple[FileChange, ...]
    scope_drift: tuple[str, ...] = ()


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


def _is_protected(path: str, deny_patterns: tuple[str, ...] = PROTECTED_PATHS) -> bool:
    for protected in deny_patterns:
        if protected.endswith("/"):
            if path.startswith(protected):
                return True
        elif path == protected:
            return True
        elif _matches_scope(path, protected):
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


def validate_file_changes(
    changes: Sequence[FileChange],
    scope: str,
    *,
    zone_patterns: tuple[str, ...] = (),
    deny_patterns: tuple[str, ...] = PROTECTED_PATHS,
) -> ValidationResult:
    """Validate changes against deny paths, zones (blocking), and scope (advisory).

    Returns ValidationResult with validated changes and any scope drift detected.
    Raises FileChangeValidationError for deny path or out-of-zone violations.

    Backward compat: if zone_patterns is empty, scope is treated as the zone
    (blocking, same as before).
    """
    scope_patterns = _scope_patterns(scope)
    effective_zones = zone_patterns if zone_patterns else scope_patterns
    validated: list[FileChange] = []
    scope_drift: list[str] = []
    seen: set[str] = set()
    for change in changes:
        path = _validate_path(change.path)
        if path in seen:
            raise FileChangeValidationError(f"{path}: duplicate path")
        seen.add(path)
        _validate_content(path, change.content)
        if _is_protected(path, deny_patterns):
            raise FileChangeValidationError(f"{path}: protected path")
        if not any(_matches_scope(path, pattern) for pattern in effective_zones):
            raise FileChangeValidationError(f"{path}: outside zone")
        if zone_patterns and not any(_matches_scope(path, pattern) for pattern in scope_patterns):
            scope_drift.append(path)
        validated.append(FileChange(path, change.content))
    return ValidationResult(
        changes=tuple(validated),
        scope_drift=tuple(scope_drift),
    )


def check_required_files(
    changes: Sequence[FileChange],
    required_patterns: tuple[str, ...],
) -> tuple[str, ...]:
    """Check that required new files exist in the changes. Returns unmatched patterns."""
    if not required_patterns:
        return ()
    new_file_paths = [c.path for c in changes if c.content is not None]
    missing: list[str] = []
    for pattern in required_patterns:
        if not any(_matches_scope(path, pattern) for path in new_file_paths):
            missing.append(pattern)
    return tuple(missing)
