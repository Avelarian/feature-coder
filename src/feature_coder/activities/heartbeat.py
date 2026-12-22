from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from datetime import timedelta
from functools import wraps
from typing import Any, ParamSpec, TypeVar

import mistralai.workflows as workflows
from mistralai.workflows import activity_heartbeat

from .. import decisions

P = ParamSpec("P")
T = TypeVar("T")


async def heartbeat_await(  # noqa: UP047
    awaitable: Coroutine[Any, Any, T], details: Callable[[], Any]
) -> T:
    task = asyncio.create_task(awaitable)
    try:
        activity_heartbeat(details())
        while True:
            done, _ = await asyncio.wait({task}, timeout=decisions.HEARTBEAT_INTERVAL_SECONDS)
            if task in done:
                return await task
            activity_heartbeat(details())
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


def heartbeat_activity(  # noqa: UP047
    *, start_to_close_timeout: timedelta
) -> Callable[[Callable[P, Coroutine[Any, Any, T]]], Callable[P, Coroutine[Any, Any, T]]]:
    def decorator(func: Callable[P, Coroutine[Any, Any, T]]) -> Callable[P, Coroutine[Any, Any, T]]:
        @wraps(func)
        async def wrapped(*args: P.args, **kwargs: P.kwargs) -> T:
            return await heartbeat_await(func(*args, **kwargs), lambda: func.__name__)

        return workflows.activity(
            start_to_close_timeout=start_to_close_timeout,
            heartbeat_timeout=timedelta(seconds=decisions.HEARTBEAT_TIMEOUT_SECONDS),
            retry_policy_max_attempts=1,
        )(wrapped)

    return decorator
