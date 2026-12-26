"""Parse .feature-coder.yml from the target repo. Minimal YAML subset parser.

Format supported (sufficient for repo config):
  deny:
    - pattern
    - pattern
  human_trigger:
    - pattern
  non_ascii_allow:
    - glob pattern (UI templates, i18n files where non-ASCII text is allowed)
  zones:
    zone-name:
      - pattern
      - pattern
  setup:
    project:
      - command
  checks:
    project:
      - command

No nested mappings beyond one level (zones.<name>, setup.<project>,
checks.<project>), no multi-line strings, no anchors.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class RepoConfig:
    """Repo-level configuration from .feature-coder.yml."""

    deny: tuple[str, ...] = ()
    human_trigger: tuple[str, ...] = ()
    non_ascii_allow: tuple[str, ...] = ()
    zones: dict[str, tuple[str, ...]] = field(default_factory=dict)
    setup: dict[str, tuple[str, ...]] = field(default_factory=dict)
    checks: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def zone_patterns(self, zone_name: str) -> tuple[str, ...]:
        """Return patterns for a zone, or empty tuple if zone is unknown."""
        return self.zones.get(zone_name, ())

    def all_zone_patterns(self) -> tuple[str, ...]:
        """Return all patterns from all zones combined."""
        result: list[str] = []
        for patterns in self.zones.values():
            result.extend(patterns)
        return tuple(result)

    def setup_commands(self, project: str) -> tuple[str, ...]:
        """Return setup commands for a project, or empty tuple if unknown."""
        return self.setup.get(project, ())

    def check_commands(self, project: str) -> tuple[str, ...]:
        """Return check commands for a project, or empty tuple if unknown."""
        return self.checks.get(project, ())


_DEFAULT_DENY: tuple[str, ...] = (
    "AGENTS.md",
    "GLOSSARY.md",
    "docs/adr/",
    ".agents/",
    ".github/workflows/",
    ".gitlab-ci.yml",
    ".circleci/",
)

_DEFAULT_ZONES: dict[str, tuple[str, ...]] = {
    "backend-feature": (
        "backend/src/**",
        "backend/tests/**",
        "backend/migrations/**",
    ),
    "backend-api": (
        "backend/src/**",
        "backend/tests/**",
        "backend/migrations/**",
    ),
    "frontend-feature": (
        "frontend/src/**",
        "frontend/tests/**",
    ),
}


def default_repo_config() -> RepoConfig:
    """Return the default config used when .feature-coder.yml is absent."""
    return RepoConfig(
        deny=_DEFAULT_DENY,
        human_trigger=(),
        zones=dict(_DEFAULT_ZONES),
    )


class RepoConfigParseError(ValueError):
    pass


def _strip_comment(line: str) -> str:
    """Remove trailing comments (naive: only full-line or preceded by space)."""
    stripped = line.rstrip()
    if not stripped or stripped.startswith("#"):
        return ""
    in_quote: str | None = None
    for i, ch in enumerate(stripped):
        if ch in ("'", '"'):
            if in_quote is None:
                in_quote = ch
            elif in_quote == ch:
                in_quote = None
        elif ch == "#" and in_quote is None and i > 0 and stripped[i - 1] == " ":
            return stripped[:i].rstrip()
    return stripped


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def parse_repo_config(text: str) -> RepoConfig:
    """Parse .feature-coder.yml content into a RepoConfig."""
    deny: list[str] = []
    human_trigger: list[str] = []
    non_ascii_allow: list[str] = []
    nested: dict[str, dict[str, list[str]]] = {
        "zones": {},
        "setup": {},
        "checks": {},
    }

    current_top_key: str | None = None
    current_nested_key: str | None = None

    for raw_line in text.splitlines():
        line = _strip_comment(raw_line)
        if not line:
            continue

        indent = len(line) - len(line.lstrip())
        stripped = line.strip()

        if indent == 0:
            current_nested_key = None
            if stripped.endswith(":"):
                key = stripped[:-1].strip()
                if key in ("deny", "human_trigger", "non_ascii_allow"):
                    current_top_key = key
                elif key in nested:
                    current_top_key = key
                else:
                    current_top_key = None
            else:
                current_top_key = None
            continue

        if current_top_key is None:
            continue

        if current_top_key in ("deny", "human_trigger", "non_ascii_allow"):
            if stripped.startswith("- "):
                value = _unquote(stripped[2:].strip())
                if value:
                    if current_top_key == "deny":
                        deny.append(value)
                    elif current_top_key == "human_trigger":
                        human_trigger.append(value)
                    else:
                        non_ascii_allow.append(value)
            continue

        section = nested[current_top_key]
        if indent == 2 and stripped.endswith(":") and not stripped.startswith("- "):
            name = _unquote(stripped[:-1].strip())
            current_nested_key = name
            if name not in section:
                section[name] = []
        elif indent >= 4 and stripped.startswith("- ") and current_nested_key is not None:
            value = _unquote(stripped[2:].strip())
            if value:
                section[current_nested_key].append(value)

    return RepoConfig(
        deny=tuple(deny),
        human_trigger=tuple(human_trigger),
        non_ascii_allow=tuple(non_ascii_allow),
        zones={name: tuple(patterns) for name, patterns in nested["zones"].items()},
        setup={name: tuple(commands) for name, commands in nested["setup"].items()},
        checks={name: tuple(commands) for name, commands in nested["checks"].items()},
    )
