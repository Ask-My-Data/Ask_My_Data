"""How a run that did not end normally leaves its session: every call answered, a stop reason.

A run stopped by an error or a cancellation still leaves a valid history, so a follow-up
question can be asked in the same session, and a trace that says why it stopped.
"""

import logging
from collections.abc import Sequence

from askmydata.harness.history import pending_calls
from askmydata.harness.models import (
    AssistantMessage,
    Message,
    SessionEndedPayload,
    SessionState,
    StopReason,
    ToolCallPayload,
    ToolMessage,
)
from askmydata.harness.tools import not_executed
from askmydata.harness.trace import EventLog, error_payload

logger = logging.getLogger(__name__)

STOPPED_BY_ERROR = "the run stopped because of an error"
STOPPED_BY_CANCEL = "the run was cancelled"


def answer_pending_calls(state: SessionState, reason: str) -> list[ToolCallPayload]:
    """Answer every call of the last reply that has no observation yet, as not executed."""
    unanswered = [
        ToolCallPayload(call=call, observation=not_executed(call, reason), duration_ms=0)
        for call in pending_calls(state.messages)
    ]
    for event in unanswered:
        state.messages.append(ToolMessage(observation=event.observation))
    return unanswered


def record_end(
    trace: EventLog,
    agent: str,
    state: SessionState,
    stop_reason: StopReason,
    error: Exception | None,
    unanswered: Sequence[ToolCallPayload],
) -> None:
    """Best effort: a trace that cannot be written must not hide why the run stopped."""
    try:
        if error is not None:
            trace.record(state.id, agent, error_payload(error))
        for event in unanswered:
            trace.record(state.id, agent, event)
        ended = SessionEndedPayload(stop_reason=stop_reason, iterations=state.iterations)
        trace.record(state.id, agent, ended)
    except Exception as trace_error:
        logger.error(
            "Could not record the end of session %s: %s", state.id, type(trace_error).__name__
        )


def without_provider_data(message: Message) -> Message:
    """Provider data is opaque and useless in a trace."""
    if isinstance(message, AssistantMessage):
        return message.model_copy(update={"provider_data": None})
    return message
