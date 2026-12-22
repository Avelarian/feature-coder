"""Lightweight constants shared by workflow and activities. No heavy imports:
the workflow module's import graph must stay sandbox-safe (no PyGithub).
"""

from __future__ import annotations

import os

TARGET_REPO = os.environ.get("FAMBANK_REPO", "Avelarian/fambank")
BASE_BRANCH = os.environ.get("FAMBANK_BASE_BRANCH", "main")
MAX_ATTEMPTS = 3

PROTECTED_PATHS: tuple[str, ...] = (
    "AGENTS.md",
    "GLOSSARY.md",
    "docs/adr/",
    ".agents/",
    ".github/workflows/",
    ".gitlab-ci.yml",
    ".circleci/",
)
