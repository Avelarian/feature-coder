from __future__ import annotations

from collections.abc import Callable
from typing import Any

from mistralai import agents
from mistralai.agents import hook as agent_hook
from pydantic import PrivateAttr

from .costing import UsageSnapshot, price_for_model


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

    def __init__(
        self,
        *,
        model: str,
        reporter: Callable[[UsageSnapshot], None],
        **data: Any,
    ) -> None:
        price_for_model(model)
        super().__init__(model=model, **data)
        self._reporter = reporter

    async def post_llm_call(
        self,
        ctx: agents.HookCallbackContext,
        invocation: agent_hook.PostLlmCall,
    ) -> None:
        del ctx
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
        self._reporter(
            UsageSnapshot.create(
                self.model,
                input_tokens=self.input_tokens,
                cached_input_tokens=self.cached_input_tokens,
                cache_write_tokens=self.cache_write_tokens,
                output_tokens=self.output_tokens,
                reasoning_tokens=self.reasoning_tokens,
                llm_calls=self.llm_calls,
                missing_usage_calls=self.missing_usage_calls,
            )
        )
