import asyncio
import unittest
from datetime import timedelta
from unittest.mock import patch

import temporalio.activity
import temporalio.workflow
from mistralai.workflows.core.sandbox import get_sandbox_restrictions
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker
from temporalio.worker.workflow_sandbox import SandboxedWorkflowRunner

from feature_coder import decisions
from feature_coder.activities.heartbeat import heartbeat_await
from feature_coder.errors import InfraError, heartbeat_attempt_cost, is_infra_error


@temporalio.activity.defn(name="heartbeat-regression-activity")
async def heartbeat_regression_activity() -> str:
    details = {"value": 0}

    async def operation() -> str:
        await asyncio.sleep(0.03)
        details["value"] = 1
        await asyncio.sleep(0.15)
        return "ok"

    return await heartbeat_await(operation(), lambda: details)


@temporalio.workflow.defn(name="heartbeat-regression-workflow")
class HeartbeatRegressionWorkflow:
    @temporalio.workflow.run
    async def run(self) -> str:
        return await temporalio.workflow.execute_activity(
            heartbeat_regression_activity,
            start_to_close_timeout=timedelta(seconds=5),
            heartbeat_timeout=timedelta(milliseconds=100),
            retry_policy=RetryPolicy(maximum_attempts=1),
        )


class TestHeartbeat(unittest.IsolatedAsyncioTestCase):
    async def test_slow_operation_heartbeats_and_returns(self) -> None:
        beats: list[dict[str, int]] = []
        original = decisions.HEARTBEAT_INTERVAL_SECONDS
        decisions.HEARTBEAT_INTERVAL_SECONDS = 0.01
        details = {"value": 0}

        async def operation() -> str:
            await asyncio.sleep(0.015)
            details["value"] = 1
            await asyncio.sleep(0.02)
            return "ok"

        try:
            with patch(
                "feature_coder.activities.heartbeat.activity_heartbeat",
                side_effect=lambda detail: beats.append(dict(detail)),
            ):
                result = await heartbeat_await(operation(), lambda: details)
        finally:
            decisions.HEARTBEAT_INTERVAL_SECONDS = original

        self.assertEqual(result, "ok")
        self.assertGreaterEqual(len(beats), 2)
        self.assertEqual(beats[0], {"value": 0})
        self.assertIn({"value": 1}, beats)

    async def test_infra_failure_carries_latest_usage_details(self) -> None:
        details = {"feature_coder_usage": 1, "attempt_cost_eur": 0.75}

        async def operation() -> None:
            raise InfraError("infra: sandbox 500")

        with (
            patch("feature_coder.activities.heartbeat.activity_heartbeat"),
            self.assertRaises(ApplicationError) as raised,
        ):
            await heartbeat_await(operation(), lambda: details)

        self.assertTrue(is_infra_error(raised.exception))
        self.assertEqual(heartbeat_attempt_cost(raised.exception), 0.75)

    async def test_hard_failure_is_not_wrapped(self) -> None:
        details = {"feature_coder_usage": 1, "attempt_cost_eur": 0.75}
        error = RuntimeError("hard failure")

        async def operation() -> None:
            raise error

        with (
            patch("feature_coder.activities.heartbeat.activity_heartbeat"),
            self.assertRaises(RuntimeError) as raised,
        ):
            await heartbeat_await(operation(), lambda: details)

        self.assertIs(raised.exception, error)

    async def test_real_temporal_activity_heartbeats_prevent_timeout(self) -> None:
        original = decisions.HEARTBEAT_INTERVAL_SECONDS
        decisions.HEARTBEAT_INTERVAL_SECONDS = 0.02
        env = await WorkflowEnvironment.start_time_skipping()
        try:
            async with Worker(
                env.client,
                task_queue="heartbeat-regression",
                workflows=[HeartbeatRegressionWorkflow],
                activities=[heartbeat_regression_activity],
                workflow_runner=SandboxedWorkflowRunner(restrictions=get_sandbox_restrictions()),
            ):
                result = await env.client.execute_workflow(
                    HeartbeatRegressionWorkflow.run,
                    id="heartbeat-regression",
                    task_queue="heartbeat-regression",
                )
        finally:
            decisions.HEARTBEAT_INTERVAL_SECONDS = original
            await env.shutdown()

        self.assertEqual(result, "ok")


if __name__ == "__main__":
    unittest.main()
