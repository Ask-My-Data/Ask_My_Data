from collections.abc import Sequence

from askmydata.harness.models import Message
from askmydata.llm.base import LLMError, LLMResponse, ToolSpec


class MockAdapter:
    def __init__(self, responses: Sequence[LLMResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[tuple[list[Message], list[ToolSpec]]] = []

    async def complete(
        self, messages: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> LLMResponse:
        self.calls.append((list(messages), list(tools)))
        if not self._responses:
            raise LLMError("Mock adapter has no scripted response left")
        return self._responses.pop(0)
