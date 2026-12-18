"""Test environment setup: runs before test modules import the SDKs (pytest and unittest)."""

import os

os.environ.setdefault("DEPLOYMENT_NAME", "feature-coder-test")
os.environ.setdefault("WORKFLOWS_DEPLOYMENT_NAME", "feature-coder-test")
os.environ["OTEL_ENABLED"] = "false"

# The SDK upserts an OtelTraceId search attribute on every workflow start; the
# local time-skipping test server has no such attribute registered, which would
# fail every activation. Neutralize it for tests (tracing nicety only).
import mistralai.workflows.core.workflow as _wf_core

_wf_core.set_otel_trace_id_in_current_workflow_execution = lambda: None  # type: ignore[attr-defined]
