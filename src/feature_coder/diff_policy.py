"""Deterministic diff policy checks. Blocking — failures consume an attempt.

Run by the worker after file validation and before the AI judge.
These checks are the authority, not advisory.
"""

from __future__ import annotations

import re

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


def _is_test_file(path: str) -> bool:
    return any(p.search(path) for p in _TEST_PATTERNS)


def check_diff_policy(
    changes: list[FileChange],
    *,
    allow_non_ascii_paths: tuple[str, ...] = (),
) -> DiffPolicyResult:
    """Run deterministic policy checks on file changes. Blocking.

    Args:
        changes: File changes to check.
        allow_non_ascii_paths: Path prefixes where non-ASCII is allowed (UI/i18n).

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

        # Non-ASCII check (unless path is allow-listed)
        allow_non_ascii = any(path.startswith(p) for p in allow_non_ascii_paths)
        if not allow_non_ascii:
            for i, line in enumerate(content.splitlines(), 1):
                for char in line:
                    if _is_non_ascii(char):
                        violations.append(
                            PolicyViolation(
                                check="non_ascii",
                                path=path,
                                message=f"non-ASCII character at line {i}: U+{ord(char):04X}",
                            )
                        )
                        break
                if violations and violations[-1].path == path:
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
