import pytest

from askmydata.llm import LLMError, LLMResponse, Message, ToolSpec, Usage
from askmydata.llm.mock import MockAdapter


def reply(text: str) -> LLMResponse:
    return LLMResponse(content=text, usage=Usage(input_tokens=1, output_tokens=1), model="mock")


def test_replays_responses_in_order() -> None:
    adapter = MockAdapter([reply("first"), reply("second")])
    question = [Message(role="user", content="hi")]
    assert adapter.complete(question).content == "first"
    assert adapter.complete(question).content == "second"


def test_records_messages_and_tools() -> None:
    adapter = MockAdapter([reply("ok")])
    messages = [Message(role="user", content="hi")]
    tools = [ToolSpec(name="list_tables", description="List tables")]
    adapter.complete(messages, tools)
    assert adapter.calls == [(messages, tools)]


def test_raises_when_script_is_exhausted() -> None:
    adapter = MockAdapter([])
    with pytest.raises(LLMError):
        adapter.complete([Message(role="user", content="hi")])
