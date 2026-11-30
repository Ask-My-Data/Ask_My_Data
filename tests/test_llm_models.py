from askmydata.llm import LLMResponse, Message, ToolCall, Usage


def make_response() -> LLMResponse:
    return LLMResponse(
        content="Looking at the schema.",
        tool_calls=[ToolCall(id="call_0", name="list_tables", arguments={"schema": "public"})],
        signatures=["sig"],
        usage=Usage(input_tokens=10, output_tokens=5),
        model="gemini-test",
        finish_reason="STOP",
    )


def test_response_json_round_trip() -> None:
    response = make_response()
    assert LLMResponse.model_validate_json(response.model_dump_json()) == response


def test_message_json_round_trip() -> None:
    message = Message(role="tool", content="3 tables", tool_call_id="call_0", name="list_tables")
    assert Message.model_validate_json(message.model_dump_json()) == message


def test_response_to_message_keeps_tool_calls() -> None:
    response = make_response()
    message = response.to_message()
    assert message.role == "assistant"
    assert message.content == response.content
    assert message.tool_calls == response.tool_calls
    assert message.signatures == ["sig"]
