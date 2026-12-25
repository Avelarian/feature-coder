from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ModelPrice:
    input_eur_per_1m: float
    cached_input_eur_per_1m: float
    output_eur_per_1m: float


_LARGE_4_PRICE = ModelPrice(
    input_eur_per_1m=0.595,
    cached_input_eur_per_1m=0.0595,
    output_eur_per_1m=1.785,
)

MODEL_PRICES: dict[str, ModelPrice] = {
    "mistral-large-4": _LARGE_4_PRICE,
    "mistral-large-4-0": _LARGE_4_PRICE,
    "mistral-large-latest": _LARGE_4_PRICE,
}


def price_for_model(model: str) -> ModelPrice:
    try:
        return MODEL_PRICES[model]
    except KeyError as error:
        raise ValueError(f"no EUR price configured for model {model!r}") from error


def price_usage(
    model: str,
    *,
    input_tokens: int,
    cached_input_tokens: int,
    output_tokens: int,
) -> float:
    if input_tokens < 0 or output_tokens < 0 or cached_input_tokens < 0:
        raise ValueError("token counts must be non-negative")
    if cached_input_tokens > input_tokens:
        raise ValueError("cached_input_tokens must not exceed input_tokens")
    price = price_for_model(model)
    uncached_input_tokens = input_tokens - cached_input_tokens
    return (
        uncached_input_tokens * price.input_eur_per_1m
        + cached_input_tokens * price.cached_input_eur_per_1m
        + output_tokens * price.output_eur_per_1m
    ) / 1_000_000.0


@dataclass(frozen=True)
class UsageSnapshot:
    model: str
    input_tokens: int = 0
    cached_input_tokens: int = 0
    cache_write_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    llm_calls: int = 0
    missing_usage_calls: int = 0
    cost_eur: float = 0.0
    min_input_tokens: int = 0
    max_input_tokens: int = 0
    mean_input_tokens: int = 0

    @classmethod
    def create(
        cls,
        model: str,
        *,
        input_tokens: int = 0,
        cached_input_tokens: int = 0,
        cache_write_tokens: int = 0,
        output_tokens: int = 0,
        reasoning_tokens: int = 0,
        llm_calls: int = 1,
        missing_usage_calls: int = 0,
        per_call_input_tokens: tuple[int, ...] = (),
    ) -> UsageSnapshot:
        if per_call_input_tokens:
            min_input = min(per_call_input_tokens)
            max_input = max(per_call_input_tokens)
            mean_input = sum(per_call_input_tokens) // len(per_call_input_tokens)
        else:
            min_input = 0
            max_input = 0
            mean_input = 0
        return cls(
            model=model,
            input_tokens=input_tokens,
            cached_input_tokens=cached_input_tokens,
            cache_write_tokens=cache_write_tokens,
            output_tokens=output_tokens,
            reasoning_tokens=reasoning_tokens,
            llm_calls=llm_calls,
            missing_usage_calls=missing_usage_calls,
            cost_eur=price_usage(
                model,
                input_tokens=input_tokens,
                cached_input_tokens=cached_input_tokens,
                output_tokens=output_tokens,
            ),
            min_input_tokens=min_input,
            max_input_tokens=max_input,
            mean_input_tokens=mean_input,
        )

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def validate(self) -> None:
        if self.llm_calls == 0:
            return
        if self.missing_usage_calls:
            raise RuntimeError("coder agent made LLM calls but reported missing token usage")
        if self.total_tokens == 0:
            raise RuntimeError("coder agent made LLM calls but reported zero token usage")

    def heartbeat_details(self, spent_before_eur: float) -> dict[str, Any]:
        return {
            "feature_coder_usage": 1,
            "model": self.model,
            "attempt_cost_eur": self.cost_eur,
            "spent_before_eur": spent_before_eur,
            "total_cost_eur": spent_before_eur + self.cost_eur,
            "input_tokens": self.input_tokens,
            "cached_input_tokens": self.cached_input_tokens,
            "cache_write_tokens": self.cache_write_tokens,
            "output_tokens": self.output_tokens,
            "reasoning_tokens": self.reasoning_tokens,
            "total_tokens": self.total_tokens,
            "llm_calls": self.llm_calls,
            "missing_usage_calls": self.missing_usage_calls,
            "min_input_tokens": self.min_input_tokens,
            "max_input_tokens": self.max_input_tokens,
            "mean_input_tokens": self.mean_input_tokens,
        }


class UsageReporter:
    def __init__(
        self,
        model: str,
        *,
        spent_before_eur: float = 0.0,
        on_report: Callable[[UsageSnapshot], None] | None = None,
    ) -> None:
        price_for_model(model)
        self._model = model
        self._spent_before_eur = spent_before_eur
        self._on_report = on_report
        self._latest: UsageSnapshot | None = None

    def report(self, snapshot: UsageSnapshot) -> None:
        if snapshot.model != self._model:
            raise ValueError(f"usage model {snapshot.model!r} does not match {self._model!r}")
        self._latest = snapshot
        if self._on_report is not None:
            self._on_report(snapshot)

    def snapshot(self) -> UsageSnapshot:
        if self._latest is not None:
            return self._latest
        return UsageSnapshot.create(self._model, llm_calls=0)

    def validate(self) -> None:
        self.snapshot().validate()

    def details(self) -> dict[str, Any]:
        return self.snapshot().heartbeat_details(self._spent_before_eur)
