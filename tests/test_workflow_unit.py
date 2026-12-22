import unittest
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

from temporalio.exceptions import TimeoutError as TemporalTimeoutError
from temporalio.exceptions import TimeoutType

from feature_coder import decisions
from feature_coder.errors import GitHubInfraError, heartbeat_attempt_cost
from feature_coder.models import CheckRun
from feature_coder.workflows.feature_coder import FeatureCoderWorkflow


class TestTicketDeadline(unittest.IsolatedAsyncioTestCase):
    async def test_deadline_pauses_before_new_work_activity(self) -> None:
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
            result = await workflow._call(
                activity,
                before_attempt=workflow._check_ticket_deadline,
            )

        self.assertEqual(result, "ok")
        self.assertEqual(calls, ["activity TimeoutError: per-ticket timeout", "activity"])

    async def test_deadline_does_not_block_finished_result_activity(self) -> None:
        workflow = FeatureCoderWorkflow()
        workflow._ticket_deadline = datetime(2020, 1, 1, tzinfo=UTC)

        async def activity() -> str:
            return "written"

        with patch.object(workflow, "_record_infra", new_callable=AsyncMock) as record:
            result = await workflow._call(activity)

        self.assertEqual(result, "written")
        record.assert_not_called()


class TestCIPolling(unittest.IsolatedAsyncioTestCase):
    async def test_pending_checks_use_timer_without_infra_retries(self) -> None:
        workflow = FeatureCoderWorkflow()
        workflow._ci_timeout_seconds = 3600
        clock = [datetime(2021, 1, 1, tzinfo=UTC)]
        green = [CheckRun(name="backend", status="completed", conclusion="success")]
        polls = [[], [], [], [], [], [], [], green]

        async def fake_call(*args: Any, **kwargs: Any) -> list[CheckRun]:
            del args, kwargs
            return polls.pop(0)

        async def sleep(seconds: float) -> None:
            clock[0] += timedelta(seconds=seconds)

        with (
            patch.object(workflow, "_call", side_effect=fake_call),
            patch.object(workflow, "_record_infra", new_callable=AsyncMock) as record,
            patch(
                "feature_coder.workflows.feature_coder.workflows.workflow.now",
                side_effect=lambda: clock[0],
            ),
            patch(
                "feature_coder.workflows.feature_coder.workflows.workflow.sleep",
                side_effect=sleep,
            ) as timer,
        ):
            result = await workflow._poll_ci("sha", ("backend",))

        self.assertEqual(result.state, "green")
        record.assert_not_called()
        self.assertEqual(timer.await_count, 7)

    async def test_ci_timeout_counts_as_infra_without_a_code_attempt(self) -> None:
        workflow = FeatureCoderWorkflow()
        workflow._ci_timeout_seconds = 1
        clock = [datetime(2021, 1, 1, tzinfo=UTC)]
        green = [CheckRun(name="backend", status="completed", conclusion="success")]
        polls = [[], green]

        async def fake_call(*args: Any, **kwargs: Any) -> list[CheckRun]:
            del args, kwargs
            return polls.pop(0)

        async def sleep(seconds: float) -> None:
            clock[0] += timedelta(seconds=seconds)

        async def record(reason: str, force_pause: bool = False) -> None:
            del force_pause
            self.assertIn("CI timeout", reason)
            clock[0] += timedelta(seconds=2)

        with (
            patch.object(workflow, "_call", side_effect=fake_call),
            patch.object(workflow, "_record_infra", side_effect=record) as infra,
            patch(
                "feature_coder.workflows.feature_coder.workflows.workflow.now",
                side_effect=lambda: clock[0],
            ),
            patch(
                "feature_coder.workflows.feature_coder.workflows.workflow.sleep",
                side_effect=sleep,
            ),
        ):
            result = await workflow._poll_ci("sha", ("backend",))

        self.assertEqual(result.state, "green")
        infra.assert_awaited_once()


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


class TestInputValidation(unittest.TestCase):
    def test_zero_max_tickets_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "max_tickets must be positive"):
            decisions.validate_max_tickets(0)

    def test_zero_ci_timeout_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "ci_timeout_seconds must be positive"):
            decisions.validate_ci_timeout_seconds(0)


if __name__ == "__main__":
    unittest.main()
