"""Deterministic human-trigger rules. A match means no auto-merge.

Evaluated by the worker after diff policy checks. Non-blocking for the attempt,
but blocks auto-merge and labels the PR needs-human.
"""

from __future__ import annotations

import re

from .models import FileChange, HumanTriggerResult

# Dependency manifest patterns
_DEPENDENCY_PATTERNS = (
    re.compile(r"(^|/)Cargo\.toml$"),
    re.compile(r"(^|/)Cargo\.lock$"),
    re.compile(r"(^|/)package\.json$"),
    re.compile(r"(^|/)package-lock\.json$"),
    re.compile(r"(^|/)yarn\.lock$"),
    re.compile(r"(^|/)pnpm-lock\.yaml$"),
    re.compile(r"(^|/)go\.(mod|sum)$"),
    re.compile(r"(^|/)requirements\.txt$"),
    re.compile(r"(^|/)pyproject\.toml$"),
    re.compile(r"(^|/)Pipfile\.lock$"),
)

# CI/build/deploy config patterns
_CI_CONFIG_PATTERNS = (
    re.compile(r"^\.github/workflows/"),
    re.compile(r"^\.gitlab-ci\.yml$"),
    re.compile(r"(^|/)Dockerfile"),
    re.compile(r"(^|/)docker-compose"),
    re.compile(r"\.tf$"),
    re.compile(r"(^|/)\.circleci/"),
    re.compile(r"(^|/)Jenkinsfile$"),
)

# Destructive SQL patterns in migration files
_DESTRUCTIVE_SQL_PATTERNS = (
    re.compile(r"\bDROP\s+(TABLE|COLUMN|INDEX|CONSTRAINT)", re.IGNORECASE),
    re.compile(r"\bTRUNCATE\b", re.IGNORECASE),
    re.compile(r"\bALTER\s+TABLE.*\bDROP\b", re.IGNORECASE | re.DOTALL),
    re.compile(r"\bALTER\s+TABLE.*\bALTER\s+COLUMN.*\bTYPE\b", re.IGNORECASE | re.DOTALL),
)

# Migration file patterns
_MIGRATION_PATTERNS = (
    re.compile(r"(^|/)migrations?/"),
    re.compile(r"\.sql$"),
)


def _is_migration_file(path: str) -> bool:
    return any(p.search(path) for p in _MIGRATION_PATTERNS)


def check_human_triggers(changes: list[FileChange]) -> HumanTriggerResult:
    """Evaluate deterministic human-trigger rules.

    A match means no auto-merge and the PR is labelled needs-human.
    Non-blocking for the attempt itself.
    """
    triggers: list[str] = []

    for change in changes:
        path = change.path
        content = change.content

        # Dependency manifests
        for pattern in _DEPENDENCY_PATTERNS:
            if pattern.search(path):
                triggers.append(f"dependency_manifest:{path}")
                break

        # CI/build/deploy config
        for pattern in _CI_CONFIG_PATTERNS:
            if pattern.search(path):
                triggers.append(f"ci_config:{path}")
                break

        # Destructive migrations
        if content is not None and _is_migration_file(path):
            for pattern in _DESTRUCTIVE_SQL_PATTERNS:
                if pattern.search(content):
                    triggers.append(f"destructive_migration:{path}")
                    break

    # Deduplicate while preserving order
    seen: set[str] = set()
    unique: list[str] = []
    for t in triggers:
        if t not in seen:
            seen.add(t)
            unique.append(t)

    return HumanTriggerResult(
        triggered=len(unique) > 0,
        triggers=tuple(unique),
    )
