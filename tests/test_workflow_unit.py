import unittest
from datetime import UTC, datetime
from unittest.mock import patch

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
        self.assertEqual(calls, ["per-ticket timeout", "activity"])


if __name__ == "__main__":
    unittest.main()
