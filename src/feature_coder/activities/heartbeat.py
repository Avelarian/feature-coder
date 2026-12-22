from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from datetime import timedelta
from functools import wraps
from typing import Any, ParamSpec, TypeVar

import mistralai.workflows as workflows
from mistralai.workflows import activity_heartbeat
from temporalio.exceptions import ApplicationError

from .. import decisions
from ..errors import is_infra_error

P = ParamSpec("P")
T = TypeVar("T")


def emit_heartbeat(details: Any) -> None:
    try:
        activity_heartbeat(details)
    except RuntimeError as error:
        if "Not in activity context" not in str(error):
            raise


async def heartbeat_await(  # noqa: UP047
    awaitable: Coroutine[Any, Any, T], details: Callable[[], Any]
) -> T:
    task = asyncio.create_task(awaitable)
    try:
        emit_heartbeat(details())
        while True:
            done, _ = await asyncio.wait({task}, timeout=decisions.HEARTBEAT_INTERVAL_SECONDS)
            if task in done:
                return await task
            emit_heartbeat(details())
    except Exception as error:
        current_details = details()
        if (
            isinstance(current_details, dict)
            and current_details.get("feature_coder_usage") == 1
            and is_infra_error(error)
        ):
            raise ApplicationError(
                str(error),
                current_details,
                type=type(error).__name__,
            ) from error
        raise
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
