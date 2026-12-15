"""Integrity rules for a session's message history.

`SessionState` does not validate in-place changes such as `messages.append()`, and checking the
whole history on every assignment would also reject the loop's normal intermediate states (a
reply whose tool calls are not answered yet). So the rules are checked here, when a session is
saved or loaded.
"""

from __future__ import annotations

from collections.abc import Sequence

from askmydata.errors import AskMyDataError
from askmydata.harness.models import AssistantMessage, Message, SystemMessage, ToolCall, ToolMessage


class InvalidHistoryError(AskMyDataError, ValueError):
    """The history breaks a rule that providers or the harness rely on."""

    code = "invalid_history"
    user_message = "The saved history of this session is invalid."


def pending_calls(messages: Sequence[Message]) -> list[ToolCall]:
    """Tool calls of the last assistant message that have no observation yet."""
    answered: set[str] = set()
    for message in reversed(messages):
        if isinstance(message, ToolMessage):
            answered.add(message.observation.call_id)
        elif isinstance(message, AssistantMessage):
            return [call for call in message.tool_calls if call.id not in answered]
        else:
            return []
    return []


def check_history(messages: Sequence[Message]) -> None:
    """Raise `InvalidHistoryError` unless the history can be sent to a model as is.

    - There is no system message: the agent adds its prompt on every model call (ADR 0002).
    - Each tool message answers a call of the assistant message just before its group, once,
      with the same tool name.
    - Every tool call is answered before the next user or assistant message, and before the
      end of the history.
    """
    open_calls: dict[str, ToolCall] = {}  # calls of the current group not answered yet
    in_group = False  # the previous message is an assistant message with calls, or a tool message

    for index, message in enumerate(messages):
        if isinstance(message, ToolMessage):
            observation = message.observation
            call = open_calls.pop(observation.call_id, None)
            if not in_group or call is None:
                raise InvalidHistoryError(
                    f"message {index}: observation {observation.call_id!r} answers no open call"
                )
            if call.name != observation.tool_name:
                raise InvalidHistoryError(
                    f"message {index}: observation {observation.call_id!r} is for tool "
                    f"{observation.tool_name!r}, but the call was to {call.name!r}"
                )
            continue

        if open_calls:
            raise InvalidHistoryError(f"message {index}: calls not answered: {sorted(open_calls)}")
        if isinstance(message, SystemMessage):
            raise InvalidHistoryError(
                f"message {index}: the system prompt comes from the agent, not from the session"
            )
        if isinstance(message, AssistantMessage):
            open_calls = {call.id: call for call in message.tool_calls}
        in_group = isinstance(message, AssistantMessage) and not message.is_final

    if open_calls:
        raise InvalidHistoryError(f"calls not answered at the end: {sorted(open_calls)}")
