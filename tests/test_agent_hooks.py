import unittest
from types import SimpleNamespace
from typing import cast

from mistralai import agents
from mistralai.agents import hook as agent_hook

from feature_coder.agent_hooks import (
    SessionTracker,
    SessionTrackerHook,
    ToolCallTracker,
    ToolLoggingHook,
    UsageMeterHook,
)
from feature_coder.costing import UsageReporter

CTX = cast(agents.HookCallbackContext, SimpleNamespace())


def invocation(usage: agents.TokenUsage | None) -> agent_hook.PostLlmCall:
    return agent_hook.PostLlmCall(
        turn_id="turn-1",
        content=[],
        text="",
        tool_calls=(),
        reasoning="",
        finish_reason="stop",
        usage=usage,
    )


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
