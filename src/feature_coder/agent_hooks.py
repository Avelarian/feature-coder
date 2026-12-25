from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any, cast

from mistralai import agents
from mistralai.agents import hook as agent_hook
from pydantic import BaseModel, PrivateAttr

from .costing import UsageSnapshot, price_for_model, price_usage

logger = logging.getLogger(__name__)


class BudgetTracker:
    """Shared state between the budget hook and the activity caller."""

    def __init__(self) -> None:
        self.exceeded = False
        self.reason = ""

    def record_exceeded(self, reason: str) -> None:
        self.exceeded = True
        self.reason = reason


def make_structured_output_hook(output_model: type[BaseModel]) -> agents.Hook:
    """Create a StructuredOutputHook for the given Pydantic model.

    Uses a runtime type parameter, so the return type is cast to agents.Hook.
    The hook validates the agent's final response against the model and asks
    the model to repair invalid output (up to max_retries times). On limit,
    the turn is rejected with capability_execution_failed.
    """
    hook: Any = agents.pattern.hook.StructuredOutputHook[output_model](  # type: ignore[valid-type]
        max_retries=2,
        on_limit="reject",
        schema_in_prompt=False,
    )
    return cast(agents.Hook, hook)


class UsageMeterHook(agents.Hook):
    model: str
    input_tokens: int = 0
    cached_input_tokens: int = 0
    cache_write_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    llm_calls: int = 0
    missing_usage_calls: int = 0

    _reporter: Callable[[UsageSnapshot], None] = PrivateAttr()
    _clock: Callable[[], float] = PrivateAttr()
    _llm_starts: dict[str, float] = PrivateAttr(default_factory=dict)
    _call_input_tokens: list[int] = PrivateAttr(default_factory=list)
    _budget_eur: float | None = PrivateAttr(default=None)
    _budget_tracker: BudgetTracker | None = PrivateAttr(default=None)

    def __init__(
        self,
        *,
        model: str,
        reporter: Callable[[UsageSnapshot], None],
        clock: Callable[[], float] = time.monotonic,
        budget_eur: float | None = None,
        budget_tracker: BudgetTracker | None = None,
        **data: Any,
    ) -> None:
        price_for_model(model)
        super().__init__(model=model, **data)
        self._reporter = reporter
        self._clock = clock
        self._budget_eur = budget_eur
        self._budget_tracker = budget_tracker

    def _cost_so_far_eur(self) -> float:
        return price_usage(
            self.model,
            input_tokens=self.input_tokens,
            cached_input_tokens=self.cached_input_tokens,
            output_tokens=self.output_tokens,
        )

    async def pre_llm_call(
        self,
        ctx: agents.HookCallbackContext,
        invocation: agent_hook.PreLlmCall,
    ) -> agents.HookDecision | None:
        del ctx
        if self._budget_eur is not None and self._budget_tracker is not None:
            cost = self._cost_so_far_eur()
            if cost >= self._budget_eur:
                reason = (
                    f"BUDGET EXHAUSTED: spent EUR {cost:.3f} of the EUR "
                    f"{self._budget_eur:.3f} budget for this ticket. Stop working "
                    "now; partial changes on disk will be collected."
                )
                self._budget_tracker.record_exceeded(reason)
                return agents.skip(reason)
        self._llm_starts[invocation.turn_id] = self._clock()
        return None

    async def post_llm_call(
        self,
        ctx: agents.HookCallbackContext,
        invocation: agent_hook.PostLlmCall,
    ) -> None:
        del ctx
        started = self._llm_starts.pop(invocation.turn_id, None)
        duration_ms = max(0.0, self._clock() - started) * 1000.0 if started is not None else 0.0
        self.llm_calls += 1
        usage = invocation.usage
        if usage is None:
            self.missing_usage_calls += 1
        else:
            self.input_tokens += usage.input_tokens
            self.cached_input_tokens += usage.cached_input_tokens
            self.cache_write_tokens += usage.cache_write_tokens
            self.output_tokens += usage.output_tokens
            self.reasoning_tokens += usage.reasoning_tokens
            self._call_input_tokens.append(usage.input_tokens)
        snapshot = UsageSnapshot.create(
            self.model,
            input_tokens=self.input_tokens,
            cached_input_tokens=self.cached_input_tokens,
            cache_write_tokens=self.cache_write_tokens,
            output_tokens=self.output_tokens,
            reasoning_tokens=self.reasoning_tokens,
            llm_calls=self.llm_calls,
            missing_usage_calls=self.missing_usage_calls,
            per_call_input_tokens=tuple(self._call_input_tokens),
        )
        logger.info(
            "agent llm call model=%s input_tokens=%d output_tokens=%d "
            "duration_ms=%.1f cumulative_cost_eur=%.6f",
            self.model,
            usage.input_tokens if usage is not None else 0,
            usage.output_tokens if usage is not None else 0,
            duration_ms,
            snapshot.cost_eur,
        )
        self._reporter(snapshot)


class SessionTracker:
    def __init__(self) -> None:
        self.session_id: str | None = None

    def capture_context(self, ctx: agents.HookCallbackContext) -> None:
        session_id = ctx.session.id
        if isinstance(session_id, str) and session_id:
            self.session_id = session_id

    async def on_event(self, event: Any) -> None:
        session_id = getattr(event, "session_id", None)
        if isinstance(session_id, str) and session_id:
            self.session_id = session_id


class SessionTrackerHook(agents.Hook):
    _tracker: SessionTracker = PrivateAttr()

    def __init__(self, tracker: SessionTracker, **data: Any) -> None:
        super().__init__(**data)
        self._tracker = tracker

    async def pre_agent_turn(
        self,
        ctx: agents.HookCallbackContext,
        invocation: agent_hook.PreAgentTurn,
    ) -> None:
        del invocation
        self._tracker.capture_context(ctx)


class ToolCallTracker:
    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._starts: dict[str, float] = {}

    def start(self, tool_call_id: str) -> None:
        self._starts[tool_call_id] = self._clock()

    def finish(self, tool_call_id: str) -> float:
        started = self._starts.pop(tool_call_id, None)
        if started is None:
            return 0.0
        return max(0.0, self._clock() - started)


class ToolLoggingHook(agents.Hook):
    _tracker: ToolCallTracker = PrivateAttr()

    def __init__(self, tracker: ToolCallTracker, **data: Any) -> None:
        super().__init__(**data)
        self._tracker = tracker

    async def pre_tool_call(
        self,
        ctx: agents.HookCallbackContext,
        call: agent_hook.PreToolCall,
    ) -> None:
        del ctx
        self._tracker.start(call.tool_call_id)

    async def post_tool_call(
        self,
        ctx: agents.HookCallbackContext,
        call: agent_hook.PostToolCall,
    ) -> None:
        del ctx
        duration_ms = self._tracker.finish(call.tool_call_id) * 1000.0
        failed = call.error is not None or call.tool_result.is_error
        outcome = "error" if failed else "ok"
        logger.info(
            "agent tool call tool=%s duration_ms=%.1f outcome=%s",
            call.tool_name,
            duration_ms,
            outcome,
        )
