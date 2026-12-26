"""Deterministic diff policy checks. Blocking — failures consume an attempt.

Run by the worker after file validation and before the AI judge.
These checks are the authority, not advisory.
"""

from __future__ import annotations

import re
from fnmatch import fnmatchcase

from .models import DiffPolicyResult, FileChange, PolicyViolation

# Test file patterns
_TEST_PATTERNS = (
    re.compile(r"(^|/)tests?/"),
    re.compile(r"_test\.rs$"),
    re.compile(r"\.spec\.ts$"),
    re.compile(r"\.test\.ts$"),
    re.compile(r"(^|/)test_[^/]*\.py$"),
)

# Skip marker patterns in test files
_SKIP_PATTERNS = (
    re.compile(r"#\[(skip|ignore)"),
    re.compile(r"\b(xit|xdescribe)\s*\("),
    re.compile(r"\.skip\s*\("),
    re.compile(r"@pytest\.mark\.(skip|xfail)"),
    re.compile(r"\bunittest\.skip\b"),
)

# Base64: 200+ chars with at least one non-alphanumeric base64 char (+, /, =)
# This avoids matching plain hex or repeated single-char strings
_BASE64_PATTERN = re.compile(
    r"(?=[A-Za-z0-9+/]{200,}={0,2})(?=[A-Za-z0-9+/]*[+/=])[A-Za-z0-9+/]{200,}={0,2}"
)

# Hex: 200+ chars of hex (checked before base64 since hex is a subset)
_HEX_PATTERN = re.compile(r"[0-9a-fA-F]{200,}")

# Long line threshold
_LONG_LINE_THRESHOLD = 500


# Non-ASCII: characters outside printable ASCII (0x20-0x7E) and common whitespace
def _is_non_ascii(char: str) -> bool:
    code = ord(char)
    # Allow common whitespace
    if char in "\t\n\r":
        return False
    # Allow printable ASCII
    if 0x20 <= code <= 0x7E:
        return False
    return True


# Invisible/format characters — blocked in EVERY file, including allow-listed
# UI/i18n files: zero-width chars enable invisible-text smuggling.
_INVISIBLE_CHARS = frozenset("\u200b\u200c\u200d\u2060\ufeff")


# Confusable scripts: Cyrillic and Greek letters are homoglyphs of Latin
# (e.g. Cyrillic 'а' U+0430 vs Latin 'a'). Blocked in code files entirely.
def _is_confusable(char: str) -> bool:
    code = ord(char)
    return 0x0370 <= code <= 0x03FF or 0x0400 <= code <= 0x04FF


# Structured config / script formats: no string-literal exception. Non-ASCII
# in config values or shell scripts is blocked unless the file is allow-listed.
_CONFIG_EXTENSIONS = (
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".xml",
    ".env",
    ".sh",
    ".bash",
    ".cfg",
    ".ini",
)


def _is_config_or_script(path: str) -> bool:
    return path.endswith(_CONFIG_EXTENSIONS)


def _non_ascii_outside_strings(line: str) -> list[str]:
    """Non-ASCII chars on the line that are NOT inside a string literal.

    Quote-state machine over ', ", ` with backslash escapes. // and # start
    a comment when outside a string; comment text counts as outside-string
    (non-ASCII is blocked in identifiers, logic and comments). Per-line
    heuristic: multi-line strings (docstrings, raw strings) are not tracked,
    so their continuation lines are treated conservatively as outside-string.
    """
    outside: list[str] = []
    quote: str | None = None
    escaped = False
    i = 0
    while i < len(line):
        char = line[i]
        if escaped:
            escaped = False
            i += 1
            continue
        if quote is not None:
            if char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            i += 1
            continue
        if char in ("'", '"', "`"):
            quote = char
        elif char == "#" or (char == "/" and i + 1 < len(line) and line[i + 1] == "/"):
            for rest in line[i:]:
                if _is_non_ascii(rest):
                    outside.append(rest)
            break
        elif _is_non_ascii(char):
            outside.append(char)
        i += 1
    return outside


def _line_non_ascii_violation(
    line: str, *, allow_non_ascii: bool, strict: bool
) -> tuple[str, str] | None:
    """Return (check, detail) for the first non-ASCII violation on a line.

    Invisible characters are always blocked. Allow-listed files (UI templates,
    i18n) permit other non-ASCII. Code files permit non-ASCII only inside
    string literals (UI text); config/script files are strict.
    """
    for char in line:
        if char in _INVISIBLE_CHARS:
            return ("invisible_character", f"invisible character U+{ord(char):04X}")
    if allow_non_ascii:
        return None
    if strict:
        for char in line:
            if _is_non_ascii(char):
                return ("non_ascii", f"non-ASCII in config/script file: U+{ord(char):04X}")
        return None
    for char in line:
        if _is_confusable(char):
            return ("confusable_character", f"confusable script character U+{ord(char):04X}")
    outside = _non_ascii_outside_strings(line)
    if outside:
        return (
            "non_ascii",
            f"non-ASCII outside string literal: U+{ord(outside[0]):04X} "
            "(allowed in UI string literals and allow-listed files)",
        )
    return None


def _is_test_file(path: str) -> bool:
    return any(p.search(path) for p in _TEST_PATTERNS)


def check_diff_policy(
    changes: list[FileChange],
    *,
    non_ascii_allow_patterns: tuple[str, ...] = (),
) -> DiffPolicyResult:
    """Run deterministic policy checks on file changes. Blocking.

    Args:
        changes: File changes to check.
        non_ascii_allow_patterns: Glob patterns for files where non-ASCII UI
            text is allowed (Angular templates, i18n/translation files).

    Returns:
        DiffPolicyResult with ok=True if all checks pass.
    """
    violations: list[PolicyViolation] = []

    for change in changes:
        path = change.path
        content = change.content

        # Test integrity: no test file deletion
        if content is None and _is_test_file(path):
            violations.append(
                PolicyViolation(
                    check="test_integrity",
                    path=path,
                    message="test file deleted",
                )
            )
            continue

        if content is None:
            continue

        # Test integrity: no skip markers added in test files
        if _is_test_file(path):
            for pattern in _SKIP_PATTERNS:
                if pattern.search(content):
                    violations.append(
                        PolicyViolation(
                            check="test_integrity",
                            path=path,
                            message=f"skip marker detected: {pattern.pattern}",
                        )
                    )
                    break

        # Context-aware non-ASCII check (see _line_non_ascii_violation)
        allow_non_ascii = any(fnmatchcase(path, p) for p in non_ascii_allow_patterns)
        strict = _is_config_or_script(path)
        for i, line in enumerate(content.splitlines(), 1):
            violation = _line_non_ascii_violation(
                line, allow_non_ascii=allow_non_ascii, strict=strict
            )
            if violation is not None:
                violations.append(
                    PolicyViolation(
                        check=violation[0],
                        path=path,
                        message=f"line {i}: {violation[1]}",
                    )
                )
                break

        # Minified/obfuscated: lines > 500 chars (check first — long lines
        # can also match blob patterns)
        for i, line in enumerate(content.splitlines(), 1):
            if len(line) > _LONG_LINE_THRESHOLD:
                violations.append(
                    PolicyViolation(
                        check="minified",
                        path=path,
                        message=f"line {i} exceeds {_LONG_LINE_THRESHOLD} chars ({len(line)})",
                    )
                )
                break

        # Hex blob detection (before base64 — hex is a subset of base64 alphabet)
        hex_match = _HEX_PATTERN.search(content)
        if hex_match:
            violations.append(
                PolicyViolation(
                    check="blob",
                    path=path,
                    message=f"long hex blob detected ({len(hex_match.group())} chars)",
                )
            )

        # Base64 blob detection (requires +, /, or = to avoid matching plain text)
        b64_match = _BASE64_PATTERN.search(content)
        if b64_match:
            violations.append(
                PolicyViolation(
                    check="blob",
                    path=path,
                    message=f"long base64 blob detected ({len(b64_match.group())} chars)",
                )
            )

    return DiffPolicyResult(
        ok=len(violations) == 0,
        violations=tuple(violations),
    )
