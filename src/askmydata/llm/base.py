from typing import Protocol

from askmydata.llm.models import LLMResponse, Message, ToolSpec


class LLMError(Exception):
    pass


class LLMAdapter(Protocol):
    def complete(
        self, messages: list[Message], tools: list[ToolSpec] | None = None
    ) -> LLMResponse: ...
