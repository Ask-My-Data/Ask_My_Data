from collections.abc import Sequence
from typing import Protocol

from askmydata.harness.models import (
    AssistantMessage,
    Message,
    NonEmptyStr,
    Record,
    TokenUsage,
    ToolSpec,
)


class LLMError(Exception):
    pass


class LLMResponse(Record):
    message: AssistantMessage
    usage: TokenUsage
    model: NonEmptyStr


class LLMAdapter(Protocol):
    async def complete(
        self, messages: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> LLMResponse: ...
