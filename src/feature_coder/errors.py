from __future__ import annotations

import re
from collections.abc import Iterator
from http import HTTPStatus

from mistralai.workflows.exceptions import WorkflowsException


class InfraError(RuntimeError):
    pass


class GitHubHardError(WorkflowsException):
    def __init__(self, message: str, *, status_code: int, body_excerpt: str) -> None:
        self.status_code = status_code
        self.body_excerpt = body_excerpt
        super().__init__(
            message=message,
            status=HTTPStatus(status_code),
            code="github_hard_error",
        )


class GitHubInfraError(InfraError):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None,
        body_excerpt: str,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.body_excerpt = body_excerpt


class MissingGitHubTokenError(RuntimeError):
    def __init__(self) -> None:
        super().__init__("GITHUB_TOKEN missing")


class GitHubVerificationError(RuntimeError):
    pass


def _error_chain(error: BaseException) -> Iterator[BaseException]:
    current: BaseException | None = error
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        cause = getattr(current, "cause", None)
        if not isinstance(cause, BaseException):
            cause = current.__cause__
        current = cause


def root_error(error: BaseException) -> BaseException:
    root = error
    for current in _error_chain(error):
        root = current
    return root


def is_infra_error(error: BaseException) -> bool:
    for current in _error_chain(error):
        error_type = getattr(current, "type", None)
        if isinstance(current, InfraError) or error_type == "InfraError":
            return True
        name = type(current).__name__.lower()
        if error_type in {"TimeoutError", "ActivityTimeoutError"} or name in {
            "timeouterror",
            "activitytimeouterror",
        }:
            return True
        message = str(current).lower()
        if "infraerror" in name or message.lstrip().startswith("infra:"):
            return True
        if "sandboxproxy" in name or "sandboxproxy" in message or "sandbox proxy" in message:
            return True
        if re.search(r"github\s+5\d\d\b", message):
            return True
        if ("sandbox" in message or "koyeb" in message) and re.search(r"\b5\d\d\b", message):
            return True
    return False
