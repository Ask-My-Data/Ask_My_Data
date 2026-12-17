from collections.abc import Sequence

from askmydata.harness.models import Message, ToolSpec
from askmydata.llm.base import LLMError, LLMResponse


class MockAdapter:
    def __init__(self, responses: Sequence[LLMResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[tuple[list[Message], list[ToolSpec]]] = []
        self.max_output_tokens: list[int | None] = []  # the cap sent with each call

    async def complete(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec] = (),
        max_output_tokens: int | None = None,
    ) -> LLMResponse:
        self.calls.append((list(messages), list(tools)))
        self.max_output_tokens.append(max_output_tokens)
        if not self._responses:
            raise LLMError("Mock adapter has no scripted response left")
        return self._responses.pop(0)
