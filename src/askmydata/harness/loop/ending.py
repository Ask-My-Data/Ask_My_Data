"""How a run that did not end normally leaves its session: every call answered, a stop reason.

A run stopped by an error or a cancellation still leaves a valid history, so a follow-up
question can be asked in the same session, and a trace that says why it stopped.
"""

from askmydata.harness.history import pending_calls
from askmydata.harness.models import (
    AssistantMessage,
    Message,
    SessionState,
    ToolCallPayload,
    ToolMessage,
)
from askmydata.harness.tools import not_executed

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


def without_provider_data(message: Message) -> Message:
    """Provider data is opaque and useless in a trace."""
    if isinstance(message, AssistantMessage):
        return message.model_copy(update={"provider_data": None})
    return message
