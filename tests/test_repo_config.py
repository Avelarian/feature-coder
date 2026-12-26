import unittest

from feature_coder.repo_config import (
    RepoConfig,
    default_repo_config,
    parse_repo_config,
)


class TestParseRepoConfig(unittest.TestCase):
    def test_parse_full_config(self) -> None:
        text = """\
deny:
  - AGENTS.md
  - .github/workflows/
  - "**/secrets/**"

human_trigger:
  - "**/Cargo.toml"
  - "**/package.json"

zones:
  backend-feature:
    - backend/src/**
    - backend/tests/**
    - backend/migrations/**
  frontend-feature:
    - frontend/src/**
"""
        config = parse_repo_config(text)

        self.assertEqual(
            config.deny,
            ("AGENTS.md", ".github/workflows/", "**/secrets/**"),
        )
        self.assertEqual(
            config.human_trigger,
            ("**/Cargo.toml", "**/package.json"),
        )
        self.assertEqual(
            config.zones["backend-feature"],
            ("backend/src/**", "backend/tests/**", "backend/migrations/**"),
        )
        self.assertEqual(
            config.zones["frontend-feature"],
            ("frontend/src/**",),
        )

    def test_parse_empty_string(self) -> None:
        config = parse_repo_config("")
        self.assertEqual(config.deny, ())
        self.assertEqual(config.human_trigger, ())
        self.assertEqual(config.non_ascii_allow, ())
        self.assertEqual(config.zones, {})

    def test_parse_non_ascii_allow(self) -> None:
        text = """\
non_ascii_allow:
  - "frontend/src/**/*.html"
  - "frontend/src/i18n/**"

deny:
  - AGENTS.md
"""
        config = parse_repo_config(text)
        self.assertEqual(
            config.non_ascii_allow,
            ("frontend/src/**/*.html", "frontend/src/i18n/**"),
        )
        self.assertEqual(config.deny, ("AGENTS.md",))

    def test_parse_comments_and_blank_lines(self) -> None:
        text = """\
# This is a comment
deny:
  # Another comment
  - AGENTS.md

# Zones section
zones:
  backend:
    - backend/src/**  # trailing comment
"""
        config = parse_repo_config(text)
        self.assertEqual(config.deny, ("AGENTS.md",))
        self.assertEqual(config.zones["backend"], ("backend/src/**",))

    def test_parse_quoted_values(self) -> None:
        text = """\
deny:
  - "AGENTS.md"
  - '.github/workflows/'
zones:
  "my-zone":
    - 'src/**'
"""
        config = parse_repo_config(text)
        self.assertEqual(config.deny, ("AGENTS.md", ".github/workflows/"))
        self.assertEqual(config.zones["my-zone"], ("src/**",))

    def test_parse_ignores_unknown_top_level_keys(self) -> None:
        text = """\
unknown_key:
  - something
deny:
  - AGENTS.md
"""
        config = parse_repo_config(text)
        self.assertEqual(config.deny, ("AGENTS.md",))

    def test_parse_setup_and_checks(self) -> None:
        text = """\
setup:
  backend:
    - cargo fetch
    - cargo build --workspace
  frontend:
    - npm ci

checks:
  backend:
    - cargo fmt --check
    - cargo clippy -- -D warnings
  frontend:
    - npx tsc --noEmit
"""
        config = parse_repo_config(text)

        self.assertEqual(
            config.setup_commands("backend"),
            ("cargo fetch", "cargo build --workspace"),
        )
        self.assertEqual(config.setup_commands("frontend"), ("npm ci",))
        self.assertEqual(config.setup_commands("unknown"), ())
        self.assertEqual(
            config.check_commands("backend"),
            ("cargo fmt --check", "cargo clippy -- -D warnings"),
        )
        self.assertEqual(config.check_commands("frontend"), ("npx tsc --noEmit",))
        self.assertEqual(config.check_commands("unknown"), ())

    def test_parse_quoted_commands(self) -> None:
        text = """\
checks:
  backend:
    - "cargo test --lib -- --exact 'my test'"
"""
        config = parse_repo_config(text)
        self.assertEqual(
            config.check_commands("backend"),
            ("cargo test --lib -- --exact 'my test'",),
        )

    def test_zone_patterns_lookup(self) -> None:
        config = RepoConfig(
            zones={"backend": ("backend/src/**",)},
        )
        self.assertEqual(config.zone_patterns("backend"), ("backend/src/**",))
        self.assertEqual(config.zone_patterns("unknown"), ())

    def test_all_zone_patterns(self) -> None:
        config = RepoConfig(
            zones={
                "backend": ("backend/src/**", "backend/tests/**"),
                "frontend": ("frontend/src/**",),
            },
        )
        all_patterns = config.all_zone_patterns()
        self.assertIn("backend/src/**", all_patterns)
        self.assertIn("backend/tests/**", all_patterns)
        self.assertIn("frontend/src/**", all_patterns)
        self.assertEqual(len(all_patterns), 3)


class TestDefaultRepoConfig(unittest.TestCase):
    def test_default_has_deny_paths(self) -> None:
        config = default_repo_config()
        self.assertIn("AGENTS.md", config.deny)
        self.assertIn(".github/workflows/", config.deny)

    def test_default_has_zones(self) -> None:
        config = default_repo_config()
        self.assertIn("backend-feature", config.zones)
        self.assertIn("frontend-feature", config.zones)
        self.assertIn("backend/src/**", config.zones["backend-feature"])

    def test_default_zone_patterns(self) -> None:
        config = default_repo_config()
        patterns = config.zone_patterns("backend-feature")
        self.assertIn("backend/src/**", patterns)
        self.assertIn("backend/tests/**", patterns)
        self.assertIn("backend/migrations/**", patterns)


if __name__ == "__main__":
    unittest.main()
