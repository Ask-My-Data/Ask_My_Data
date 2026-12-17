"""`ask`: the entry point the API and the CLI call to answer a question (F04).

A question ends with an `Answer` or a `Failure`, never with an exception or an empty answer. The
supervisor already ends every failed run with an exception (it never returns a partial answer,
see `docs/supervisor.md`); `ask` turns that exception into a `Failure` the user can read.
Error types and their codes: `docs/errors.md`.
"""

import logging

from askmydata.agents.base import RunContext
from askmydata.agents.supervisor import Answer, Supervisor
from askmydata.errors import AskMyDataError, error_code, is_retryable, root_cause, user_message
from askmydata.harness.models import FailurePayload, NonEmptyStr, Record
from askmydata.harness.trace import EventLog

logger = logging.getLogger(__name__)

ACTOR = "supervisor"
"""The `failure` event belongs to the supervisor, like the `answer` event it replaces."""


class Failure(Record):
    """Why a question has no answer, in words that are safe to show the user.

    `message` never quotes the exception: no SQL, data values, driver text or secrets. The
    details are in the trace of `session_id`. `retryable` tells the user whether asking again
    later can help (for example when the model or the source was unavailable).
    """

    code: NonEmptyStr
    message: NonEmptyStr
    retryable: bool
    session_id: NonEmptyStr


def to_failure(error: BaseException, session_id: str) -> Failure:
    """The failure shown for `error`, described by its root cause (`root_cause`).

    An exception that is not ours is an `internal_error`.
    """
    cause = root_cause(error)
    return Failure(
        code=error_code(cause),
        message=user_message(cause),
        retryable=is_retryable(cause),
        session_id=session_id,
    )


async def ask(
    supervisor: Supervisor,
    question: str,
    data_source: str,
    context: RunContext | None = None,
) -> Answer | Failure:
    """Answer `question` about `data_source`, or explain why it cannot be answered.

    `context` is the user's session (a new one by default). A failure is recorded there as a
    `failure` event. Cancellation (`CancelledError`, the client went away) is not a failure of
    the question: it is raised as is.
    """
    context = context or RunContext()
    try:
        return await supervisor.answer(question, data_source, context)
    except Exception as error:
        if not isinstance(error, AskMyDataError):
            logger.exception("Session %s failed because of an internal error", context.session_id)
        failure = to_failure(error, context.session_id)
        _record(supervisor.trace, failure, error)
        return failure


def _record(trace: EventLog, failure: Failure, error: Exception) -> None:
    """Best effort: a trace that cannot be written must not hide the failure from the user."""
    payload = FailurePayload(
        code=failure.code,
        error_type=type(root_cause(error)).__name__,
        message=failure.message,
        retryable=failure.retryable,
    )
    try:
        trace.record(failure.session_id, ACTOR, payload)
    except Exception as trace_error:
        logger.error(
            "Could not record the failure of session %s: %s",
            failure.session_id,
            type(trace_error).__name__,
        )
