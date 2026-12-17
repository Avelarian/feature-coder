"""Shared connector slots (kept in a light module to avoid import cycles)."""

from mistralai.workflows.plugins.mistralai.connectors import connector

github_slot = connector("github_app", run_as="deployment", auto_auth=False)
