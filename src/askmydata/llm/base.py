from collections.abc import Sequence
from typing import Protocol

from pydantic import Field, JsonValue

from askmydata.harness.models import AssistantMessage, Message, NonEmptyStr, Record, TokenUsage


class LLMError(Exception):
    pass


def _empty_object_schema() -> dict[str, JsonValue]:
    return {"type": "object", "properties": {}}


class ToolSpec(Record):
    name: NonEmptyStr
    description: NonEmptyStr
    parameters: dict[str, JsonValue] = Field(default_factory=_empty_object_schema)


class LLMResponse(Record):
    message: AssistantMessage
    usage: TokenUsage
    model: NonEmptyStr


class LLMAdapter(Protocol):
    async def complete(
        self, messages: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> LLMResponse: ...
