"""Base of every error the project raises on purpose. Types and codes: `docs/errors.md`.

Each error class declares, for its whole type:

- `code`: a stable identifier, written in traces, tool observations and user failures;
- `retryable`: whether running the same operation again can succeed (read by retry policies);
- `user_message`: what the user is told. It never quotes the exception message, which can
  contain SQL, data values or driver text: details stay in the trace of the session.

This module imports nothing from the project, so every layer can use it.
"""

from typing import ClassVar


class AskMyDataError(Exception):
    """An expected failure, with a stable code and a message that is safe to show the user."""

    code: ClassVar[str] = "error"
    retryable: ClassVar[bool] = False
    user_message: ClassVar[str] = "The question could not be answered."


INTERNAL_ERROR_CODE = "internal_error"
"""The code of any exception that is not an `AskMyDataError`: a bug, never retried."""

INTERNAL_ERROR_MESSAGE = "The question could not be answered because of an internal error."


def root_cause(error: BaseException) -> BaseException:
    """The deepest of our errors in the `raise ... from` chain of `error`, or `error` itself.

    Agents wrap the errors they cannot handle (`AgentError(...) from LLMConfigError`): the
    deepest one says best what went wrong and whether a new try can help.
    """
    seen = {id(error)}
    cause = error.__cause__
    while isinstance(cause, AskMyDataError) and id(cause) not in seen:
        seen.add(id(cause))
        error, cause = cause, cause.__cause__
    return error


def error_code(error: BaseException) -> str:
    return error.code if isinstance(error, AskMyDataError) else INTERNAL_ERROR_CODE


def is_retryable(error: BaseException) -> bool:
    return isinstance(error, AskMyDataError) and error.retryable


def user_message(error: BaseException) -> str:
    return error.user_message if isinstance(error, AskMyDataError) else INTERNAL_ERROR_MESSAGE
