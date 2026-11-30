from askmydata.llm.base import LLMError
from askmydata.llm.models import LLMResponse, Message, ToolSpec


class MockAdapter:
    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[tuple[list[Message], list[ToolSpec]]] = []

    def complete(self, messages: list[Message], tools: list[ToolSpec] | None = None) -> LLMResponse:
        self.calls.append((list(messages), list(tools or [])))
        if not self._responses:
            raise LLMError("Mock adapter has no scripted response left")
        return self._responses.pop(0)
