"""Context-window policy: choose which messages are sent to the model (see ADR 0002).

The session keeps its full history. Before each model call, `fit_context` builds a smaller
copy that fits the token budget, in this order:

1. Shorten the outputs of old tool observations, oldest first.
2. Drop whole earlier turns, oldest first.
3. Drop whole tool-call groups of the current turn, oldest first.

The system message, the current question and the latest group are always kept. Assistant
messages are never modified, so a kept message keeps its `provider_data`. A group (an
assistant message and the tool messages answering it) is kept or dropped as a whole, because
providers reject a call without an answer or an answer without a call.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Self

from pydantic import Field, model_validator

from askmydata.errors import AskMyDataError
from askmydata.harness.models import (
    AssistantMessage,
    Message,
    Record,
    SystemMessage,
    ToolMessage,
    ToolSpec,
    UserMessage,
)

DEFAULT_MAX_TOKENS = 32_000
"""Default token budget of one model call, kept well below the window of the supported models."""

DEFAULT_RESERVED_OUTPUT_TOKENS = 4_000
"""Default part of the budget left for the model's answer."""

CHARS_PER_TOKEN = 4
"""Rough average for English text and JSON. The budget is set with a margin to absorb errors."""

MESSAGE_OVERHEAD_TOKENS = 4
"""Tokens a provider adds around each message or tool declaration (role, separators)."""

OMITTED_OUTPUT = "[output omitted to fit the context window; run the tool again if needed]"


class ContextLimits(Record):
    """Token budget of one model call, as estimated by `estimate_tokens`."""

    max_tokens: int = Field(default=DEFAULT_MAX_TOKENS, ge=1)
    reserved_output_tokens: int = Field(default=DEFAULT_RESERVED_OUTPUT_TOKENS, ge=0)

    @model_validator(mode="after")
    def _reserve_fits(self) -> Self:
        if self.reserved_output_tokens >= self.max_tokens:
            raise ValueError("reserved_output_tokens must be lower than max_tokens")
        return self


class ContextExhaustedError(AskMyDataError):
    """Even the messages that are always kept do not fit the budget."""

    code = "context_exhausted"
    user_message = "The conversation no longer fits the model's context. Start a new session."


def estimate_tokens(item: Record) -> int:
    """Estimate the tokens of a message or tool spec from its JSON size, without a model call."""
    return MESSAGE_OVERHEAD_TOKENS + math.ceil(len(item.model_dump_json()) / CHARS_PER_TOKEN)


def fit_context(
    messages: Sequence[Message], tools: Sequence[ToolSpec], limits: ContextLimits
) -> list[Message]:
    """Return the messages to send, estimated to fit the budget with `tools`.

    Raises `ContextExhaustedError` if the messages that are always kept do not fit.
    """
    budget = (
        limits.max_tokens
        - limits.reserved_output_tokens
        - sum(estimate_tokens(spec) for spec in tools)
    )
    view = list(messages)
    sizes = [estimate_tokens(message) for message in view]
    total = sum(sizes)
    if total <= budget:
        return view

    old_turns, current_groups = _segments(view)
    protected_from = current_groups[-1].start if current_groups else len(view)

    # 1. Shorten old tool outputs, oldest first.
    for index in range(protected_from):
        shortened = _shorten(view[index])
        if shortened is None:
            continue
        new_size = estimate_tokens(shortened)
        if new_size < sizes[index]:
            view[index] = shortened
            total -= sizes[index] - new_size
            sizes[index] = new_size
            if total <= budget:
                return view

    # 2 and 3. Drop earlier turns, then groups of the current turn except the latest.
    dropped: set[int] = set()
    for segment in [*old_turns, *current_groups[:-1]]:
        dropped.update(segment)
        total -= sum(sizes[i] for i in segment)
        if total <= budget:
            return [message for i, message in enumerate(view) if i not in dropped]

    raise ContextExhaustedError(
        f"the messages that must be kept need about {total} tokens, "
        f"but the budget is {budget} tokens"
    )


def _segments(messages: Sequence[Message]) -> tuple[list[range], list[range]]:
    """Split the history into earlier turns and the groups of the current turn.

    The current turn starts at the last user message, which stays outside both lists so it is
    never dropped. Without any user message, everything after the system message counts as
    the current turn.
    """
    start = 1 if messages and isinstance(messages[0], SystemMessage) else 0
    users = [i for i, m in enumerate(messages) if isinstance(m, UserMessage)]
    if not users:
        return [], _split(messages, start, len(messages), AssistantMessage)
    question = users[-1]
    old_turns = _split(messages, start, question, UserMessage)
    current_groups = _split(messages, question + 1, len(messages), AssistantMessage)
    return old_turns, current_groups


def _split(
    messages: Sequence[Message], start: int, end: int, boundary: type[Record]
) -> list[range]:
    """Split `messages[start:end]` into ranges, starting a new one at each `boundary` message."""
    if start >= end:
        return []
    starts = [i for i in range(start, end) if i == start or isinstance(messages[i], boundary)]
    return [range(s, e) for s, e in zip(starts, [*starts[1:], end], strict=True)]


def _shorten(message: Message) -> ToolMessage | None:
    """A copy of a successful tool message without its output, or None if nothing can be cut."""
    if not isinstance(message, ToolMessage):
        return None
    observation = message.observation
    if observation.status != "ok" or observation.output in (None, OMITTED_OUTPUT):
        return None
    return ToolMessage(observation=observation.model_copy(update={"output": OMITTED_OUTPUT}))
