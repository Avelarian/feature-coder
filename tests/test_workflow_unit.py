import unittest
from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

from temporalio.exceptions import TimeoutError as TemporalTimeoutError
from temporalio.exceptions import TimeoutType

from feature_coder import decisions
from feature_coder.errors import GitHubInfraError, heartbeat_attempt_cost
from feature_coder.workflows.feature_coder import FeatureCoderWorkflow


class TestTicketDeadline(unittest.IsolatedAsyncioTestCase):
    async def test_deadline_pauses_before_retrying_same_activity(self) -> None:
        workflow = FeatureCoderWorkflow()
        workflow._ticket_deadline = datetime(2020, 1, 1, tzinfo=UTC)
        calls: list[str] = []

        async def activity() -> str:
            calls.append("activity")
            return "ok"

        async def record(reason: str, force_pause: bool = False) -> None:
            calls.append(reason)
            self.assertTrue(force_pause)
            workflow._ticket_deadline = None

        with (
            patch(
                "feature_coder.workflows.feature_coder.workflows.workflow.now",
                return_value=datetime(2021, 1, 1, tzinfo=UTC),
            ),
            patch.object(workflow, "_record_infra", side_effect=record),
        ):
            result = await workflow._call(activity)

        self.assertEqual(result, "ok")
        self.assertEqual(calls, ["activity TimeoutError: per-ticket timeout", "activity"])


class TestInfraRecording(unittest.IsolatedAsyncioTestCase):
    async def test_retry_record_has_activity_type_retry_and_delay(self) -> None:
        workflow = FeatureCoderWorkflow()
        calls = 0

        async def activity() -> str:
            nonlocal calls
            calls += 1
            if calls == 1:
                try:
                    raise GitHubInfraError(
                        "infra: GitHub 503: unavailable",
                        status_code=503,
                        body_excerpt="unavailable",
                    )
                except GitHubInfraError as error:
                    raise RuntimeError("activity failed") from error
            return "ok"

        with (
            patch(
                "feature_coder.workflows.feature_coder.workflows.workflow.now",
                return_value=datetime(2021, 1, 1, tzinfo=UTC),
            ),
            patch(
                "feature_coder.workflows.feature_coder.workflows.workflow.sleep",
                new_callable=AsyncMock,
            ) as sleep,
            patch("feature_coder.workflows.feature_coder.logger", create=True) as logger,
        ):
            result = await workflow._call(activity)

        self.assertEqual(result, "ok")
        note = workflow._infra_notes[0]
        self.assertIn("activity", note)
        self.assertIn("GitHubInfraError", note)
        self.assertIn("retry=1", note)
        self.assertIn("delay=5s", note)
        sleep.assert_awaited_once_with(5)
        logger.warning.assert_called_once()


class TestHeartbeatCostRecovery(unittest.TestCase):
    def test_reads_last_heartbeat_details_from_the_error_chain(self) -> None:
        timeout = TemporalTimeoutError(
            "activity Heartbeat timeout",
            type=TimeoutType.HEARTBEAT,
            last_heartbeat_details=[{"feature_coder_usage": 1, "attempt_cost_eur": 0.75}],
        )
        error = RuntimeError("activity failed")
        error.__cause__ = timeout

        self.assertEqual(heartbeat_attempt_cost(error), 0.75)

    def test_ignores_errors_without_usage_details(self) -> None:
        self.assertIsNone(heartbeat_attempt_cost(RuntimeError("failed")))


class TestMaxTicketsInput(unittest.TestCase):
    def test_zero_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "max_tickets must be positive"):
            decisions.validate_max_tickets(0)


if __name__ == "__main__":
    unittest.main()
