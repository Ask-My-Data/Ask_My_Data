import asyncio

import pytest

from askmydata.harness.models import AssistantMessage, TokenUsage, UserMessage
from askmydata.llm import LLMError, LLMResponse, ToolSpec
from askmydata.llm.mock import MockAdapter

QUESTION = [UserMessage(content="How many orders?")]


def reply(text: str) -> LLMResponse:
    return LLMResponse(message=AssistantMessage(content=text), usage=TokenUsage(), model="mock")


def test_replays_responses_in_order() -> None:
    adapter = MockAdapter([reply("first"), reply("second")])
    assert asyncio.run(adapter.complete(QUESTION)).message.content == "first"
    assert asyncio.run(adapter.complete(QUESTION)).message.content == "second"


def test_records_messages_and_tools() -> None:
    adapter = MockAdapter([reply("ok")])
    tools = [ToolSpec(name="list_tables", description="List tables")]
    asyncio.run(adapter.complete(QUESTION, tools))
    assert adapter.calls == [(QUESTION, tools)]


def test_raises_when_script_is_exhausted() -> None:
    with pytest.raises(LLMError):
        asyncio.run(MockAdapter([]).complete(QUESTION))
