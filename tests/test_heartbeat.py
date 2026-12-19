import asyncio
import unittest
from unittest.mock import patch

from feature_coder import decisions
from feature_coder.activities.heartbeat import heartbeat_await


class TestHeartbeat(unittest.IsolatedAsyncioTestCase):
    async def test_slow_operation_heartbeats_and_returns(self) -> None:
        beats: list[str] = []
        original = decisions.HEARTBEAT_INTERVAL_SECONDS
        decisions.HEARTBEAT_INTERVAL_SECONDS = 0.01
        try:
            with patch(
                "feature_coder.activities.heartbeat.activity_heartbeat",
                side_effect=lambda detail: beats.append(detail),
            ):
                result = await heartbeat_await(asyncio.sleep(0.035, result="ok"), "T1")
        finally:
            decisions.HEARTBEAT_INTERVAL_SECONDS = original
        self.assertEqual(result, "ok")
        self.assertGreaterEqual(len(beats), 1)
        self.assertTrue(all(detail == "T1" for detail in beats))


if __name__ == "__main__":
    unittest.main()
