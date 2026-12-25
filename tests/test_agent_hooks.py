import unittest
from types import SimpleNamespace
from typing import cast

from mistralai import agents
from mistralai.agents import hook as agent_hook

from feature_coder.agent_hooks import (
    BudgetTracker,
    SessionTracker,
    SessionTrackerHook,
    ToolCallTracker,
    ToolLoggingHook,
    UsageMeterHook,
)
from feature_coder.costing import UsageReporter

CTX = cast(agents.HookCallbackContext, SimpleNamespace())


def invocation(
    usage: agents.TokenUsage | None,
    *,
    turn_id: str = "turn-1",
) -> agent_hook.PostLlmCall:
    return agent_hook.PostLlmCall(
        turn_id=turn_id,
        content=[],
        text="",
        tool_calls=(),
        reasoning="",
        finish_reason="stop",
        usage=usage,
    )


def pre_invocation(turn_id: str = "turn-1") -> agent_hook.PreLlmCall:
    return agent_hook.PreLlmCall(turn_id=turn_id)


def usage(
    input_tokens: int,
    output_tokens: int,
    *,
    cached_input_tokens: int = 0,
    reasoning_tokens: int = 0,
) -> agents.TokenUsage:
    return agents.TokenUsage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=input_tokens + output_tokens,
        cached_input_tokens=cached_input_tokens,
        reasoning_tokens=reasoning_tokens,
    )


class TestUsageMeterHook(unittest.IsolatedAsyncioTestCase):
    async def test_post_llm_call_usage_accumulates_and_publishes(self) -> None:
        published: list[dict[str, object]] = []
        reporter = UsageReporter(
            "mistral-large-4-0",
            spent_before_eur=0.25,
            on_report=lambda _: published.append(reporter.details()),
        )
        meter = UsageMeterHook(model="mistral-large-4-0", reporter=reporter.report)

        await meter.post_llm_call(
            CTX,
            invocation(usage(1_000, 500, cached_input_tokens=100, reasoning_tokens=50)),
        )
        await meter.post_llm_call(
            CTX,
            invocation(usage(2_000, 700, cached_input_tokens=200, reasoning_tokens=70)),
        )

        snapshot = reporter.snapshot()
        self.assertEqual(snapshot.llm_calls, 2)
        self.assertEqual(snapshot.input_tokens, 3_000)
        self.assertEqual(snapshot.cached_input_tokens, 300)
        self.assertEqual(snapshot.output_tokens, 1_200)
        self.assertEqual(snapshot.reasoning_tokens, 120)
        expected = ((3_000 - 300) * 0.595 + 300 * 0.0595 + 1_200 * 1.785) / 1_000_000
        self.assertAlmostEqual(snapshot.cost_eur, expected)
        self.assertEqual(len(published), 2)
        self.assertEqual(published[-1]["total_cost_eur"], 0.25 + expected)
        reporter.validate()

    async def test_missing_usage_after_an_llm_call_is_an_error(self) -> None:
        reporter = UsageReporter("mistral-large-4-0")
        meter = UsageMeterHook(model="mistral-large-4-0", reporter=reporter.report)

        await meter.post_llm_call(CTX, invocation(None))

        self.assertEqual(reporter.snapshot().llm_calls, 1)
        self.assertEqual(reporter.snapshot().missing_usage_calls, 1)
        with self.assertRaisesRegex(RuntimeError, "missing token usage"):
            reporter.validate()

    async def test_zero_usage_after_an_llm_call_is_an_error(self) -> None:
        reporter = UsageReporter("mistral-large-4-0")
        meter = UsageMeterHook(model="mistral-large-4-0", reporter=reporter.report)

        await meter.post_llm_call(CTX, invocation(usage(0, 0)))

        with self.assertRaisesRegex(RuntimeError, "zero token usage"):
            reporter.validate()

    def test_no_llm_calls_is_valid_for_an_idempotent_replay(self) -> None:
        reporter = UsageReporter("mistral-large-4-0")

        reporter.validate()

        self.assertEqual(reporter.snapshot().cost_eur, 0.0)

    def test_unknown_model_fails_when_the_hook_is_built(self) -> None:
        with self.assertRaisesRegex(ValueError, "no EUR price configured"):
            reporter = UsageReporter("unknown-model")
            UsageMeterHook(model="unknown-model", reporter=reporter.report)

    async def test_llm_call_log_has_model_tokens_duration_and_cost_without_content(self) -> None:
        times = iter([10.0, 10.250])
        reporter = UsageReporter("mistral-large-4-0")
        meter = UsageMeterHook(
            model="mistral-large-4-0",
            reporter=reporter.report,
            clock=lambda: next(times),
        )
        post = agent_hook.PostLlmCall(
            turn_id="turn-log",
            content=[],
            text="secret-chain-of-thought",
            tool_calls=(),
            reasoning="sensitive-reasoning",
            finish_reason="stop",
            usage=usage(1_000, 500),
        )

        with self.assertLogs("feature_coder.agent_hooks", level="INFO") as logs:
            await meter.pre_llm_call(CTX, pre_invocation("turn-log"))
            await meter.post_llm_call(CTX, post)

        self.assertEqual(len(logs.output), 1)
        line = logs.output[0]
        self.assertIn("model=mistral-large-4-0", line)
        self.assertIn("input_tokens=1000", line)
        self.assertIn("output_tokens=500", line)
        self.assertIn("duration_ms=250.0", line)
        self.assertIn("cumulative_cost_eur=", line)
        self.assertNotIn("secret-chain-of-thought", line)
        self.assertNotIn("sensitive-reasoning", line)

    async def test_llm_call_log_cumulative_cost_accumulates(self) -> None:
        times = iter([0.0, 0.1, 0.1, 0.3])
        reporter = UsageReporter("mistral-large-4-0")
        meter = UsageMeterHook(
            model="mistral-large-4-0",
            reporter=reporter.report,
            clock=lambda: next(times),
        )

        with self.assertLogs("feature_coder.agent_hooks", level="INFO") as logs:
            await meter.pre_llm_call(CTX, pre_invocation("turn-a"))
            await meter.post_llm_call(CTX, invocation(usage(1_000, 0), turn_id="turn-a"))
            await meter.pre_llm_call(CTX, pre_invocation("turn-b"))
            await meter.post_llm_call(CTX, invocation(usage(1_000, 0), turn_id="turn-b"))

        self.assertEqual(len(logs.output), 2)
        first_cost = float(logs.output[0].split("cumulative_cost_eur=")[1])
        second_cost = float(logs.output[1].split("cumulative_cost_eur=")[1])
        self.assertGreater(second_cost, first_cost)

    async def test_llm_call_log_handles_missing_usage(self) -> None:
        times = iter([5.0, 5.1])
        reporter = UsageReporter("mistral-large-4-0")
        meter = UsageMeterHook(
            model="mistral-large-4-0",
            reporter=reporter.report,
            clock=lambda: next(times),
        )

        with self.assertLogs("feature_coder.agent_hooks", level="INFO") as logs:
            await meter.pre_llm_call(CTX, pre_invocation("turn-missing"))
            await meter.post_llm_call(CTX, invocation(None, turn_id="turn-missing"))

        self.assertEqual(len(logs.output), 1)
        line = logs.output[0]
        self.assertIn("input_tokens=0", line)
        self.assertIn("output_tokens=0", line)
        self.assertIn("duration_ms=100.0", line)

    async def test_llm_call_log_without_pre_call_reports_zero_duration(self) -> None:
        reporter = UsageReporter("mistral-large-4-0")
        meter = UsageMeterHook(
            model="mistral-large-4-0",
            reporter=reporter.report,
        )

        with self.assertLogs("feature_coder.agent_hooks", level="INFO") as logs:
            await meter.post_llm_call(CTX, invocation(usage(100, 50), turn_id="turn-orphan"))

        self.assertEqual(len(logs.output), 1)
        self.assertIn("duration_ms=0.0", logs.output[0])


class TestUsageMeterHookBudget(unittest.IsolatedAsyncioTestCase):
    async def test_pre_llm_call_skips_when_budget_exhausted(self) -> None:
        tracker = BudgetTracker()
        meter = UsageMeterHook(
            model="mistral-large-4-0",
            reporter=lambda _: None,
            budget_eur=0.001,
            budget_tracker=tracker,
        )
        # Spend more than the budget with one big call.
        await meter.post_llm_call(CTX, invocation(usage(10_000, 5_000)))
        self.assertFalse(tracker.exceeded)

        decision = await meter.pre_llm_call(CTX, pre_invocation("turn-2"))
        self.assertIsNotNone(decision)
        assert decision is not None
        self.assertEqual(decision.kind, "skip")
        self.assertTrue(tracker.exceeded)
        self.assertIn("BUDGET EXHAUSTED", tracker.reason)

    async def test_pre_llm_call_continues_within_budget(self) -> None:
        tracker = BudgetTracker()
        meter = UsageMeterHook(
            model="mistral-large-4-0",
            reporter=lambda _: None,
            budget_eur=100.0,
            budget_tracker=tracker,
        )
        await meter.post_llm_call(CTX, invocation(usage(1_000, 500)))
        decision = await meter.pre_llm_call(CTX, pre_invocation("turn-2"))
        self.assertIsNone(decision)
        self.assertFalse(tracker.exceeded)

    async def test_no_budget_never_skips(self) -> None:
        meter = UsageMeterHook(model="mistral-large-4-0", reporter=lambda _: None)
        await meter.post_llm_call(CTX, invocation(usage(10_000_000, 5_000_000)))
        decision = await meter.pre_llm_call(CTX, pre_invocation("turn-2"))
        self.assertIsNone(decision)


class TestUsageMeterHookStats(unittest.IsolatedAsyncioTestCase):
    async def test_per_call_input_token_stats(self) -> None:
        reporter = UsageReporter("mistral-large-4-0")
        meter = UsageMeterHook(model="mistral-large-4-0", reporter=reporter.report)
        await meter.post_llm_call(CTX, invocation(usage(1_000, 100), turn_id="t1"))
        await meter.post_llm_call(CTX, invocation(usage(3_000, 100), turn_id="t2"))
        await meter.post_llm_call(CTX, invocation(usage(2_000, 100), turn_id="t3"))

        snapshot = reporter.snapshot()
        self.assertEqual(snapshot.min_input_tokens, 1_000)
        self.assertEqual(snapshot.max_input_tokens, 3_000)
        self.assertEqual(snapshot.mean_input_tokens, 2_000)

    async def test_stats_in_heartbeat_details(self) -> None:
        reporter = UsageReporter("mistral-large-4-0")
        meter = UsageMeterHook(model="mistral-large-4-0", reporter=reporter.report)
        await meter.post_llm_call(CTX, invocation(usage(1_000, 100)))
        await meter.post_llm_call(CTX, invocation(usage(3_000, 100), turn_id="t2"))
        details = reporter.details()
        self.assertEqual(details["min_input_tokens"], 1_000)
        self.assertEqual(details["max_input_tokens"], 3_000)
        self.assertEqual(details["mean_input_tokens"], 2_000)


class TestSessionTrackerHook(unittest.IsolatedAsyncioTestCase):
    async def test_pre_agent_turn_captures_session_id(self) -> None:
        tracker = SessionTracker()
        hook = SessionTrackerHook(tracker)
        ctx = cast(
            agents.HookCallbackContext,
            SimpleNamespace(session=SimpleNamespace(id="session-1")),
        )

        await hook.pre_agent_turn(ctx, cast(agent_hook.PreAgentTurn, SimpleNamespace()))

        self.assertEqual(tracker.session_id, "session-1")


class TestToolLoggingHook(unittest.IsolatedAsyncioTestCase):
    async def test_tool_log_has_name_duration_and_ok_without_content(self) -> None:
        times = iter([10.0, 10.125])
        hook = ToolLoggingHook(ToolCallTracker(clock=lambda: next(times)))
        pre = cast(
            agent_hook.PreToolCall,
            SimpleNamespace(tool_call_id="call-1", tool_name="file_system.bash"),
        )
        post = cast(
            agent_hook.PostToolCall,
            SimpleNamespace(
                tool_call_id="call-1",
                tool_name="file_system.bash",
                tool_result=SimpleNamespace(is_error=False),
                error=None,
                arguments={"command": "secret-command"},
            ),
        )

        with self.assertLogs("feature_coder.agent_hooks", level="INFO") as logs:
            await hook.pre_tool_call(CTX, pre)
            await hook.post_tool_call(CTX, post)

        self.assertEqual(len(logs.output), 1)
        self.assertIn("file_system.bash", logs.output[0])
        self.assertIn("125.0", logs.output[0])
        self.assertIn("outcome=ok", logs.output[0])
        self.assertNotIn("secret-command", logs.output[0])

    async def test_tool_log_marks_error_without_error_content(self) -> None:
        times = iter([20.0, 20.05])
        hook = ToolLoggingHook(ToolCallTracker(clock=lambda: next(times)))
        pre = cast(
            agent_hook.PreToolCall,
            SimpleNamespace(tool_call_id="call-2", tool_name="file_system.read"),
        )
        post = cast(
            agent_hook.PostToolCall,
            SimpleNamespace(
                tool_call_id="call-2",
                tool_name="file_system.read",
                tool_result=SimpleNamespace(is_error=True),
                error=SimpleNamespace(message="sensitive-error"),
            ),
        )

        with self.assertLogs("feature_coder.agent_hooks", level="INFO") as logs:
            await hook.pre_tool_call(CTX, pre)
            await hook.post_tool_call(CTX, post)

        self.assertEqual(len(logs.output), 1)
        self.assertIn("outcome=error", logs.output[0])
        self.assertNotIn("sensitive-error", logs.output[0])


if __name__ == "__main__":
    unittest.main()
