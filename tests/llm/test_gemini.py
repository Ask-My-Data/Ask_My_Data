import asyncio
import json
from typing import Any

import httpx
import pytest

from askmydata.harness.models import (
    AssistantMessage,
    Message,
    Observation,
    SystemMessage,
    ToolCall,
    ToolMessage,
    UserMessage,
)
from askmydata.llm import LLMError, LLMResponse, ToolSpec
from askmydata.llm.gemini import GeminiAdapter, build_request

TOOL_CALL_STEPS: list[dict[str, Any]] = [
    {"type": "thought", "signature": "sig-1"},
    {"type": "function_call", "id": "call_42", "name": "count_orders", "arguments": {"year": 2025}},
]

TOOL_CALL_ANSWER = {
    "status": "requires_action",
    "model": "gemini-test",
    "steps": TOOL_CALL_STEPS,
    "usage": {"total_input_tokens": 63, "total_output_tokens": 17, "total_thought_tokens": 5},
}

TEXT_ANSWER = {
    "status": "completed",
    "model": "gemini-test",
    "steps": [
        {"type": "thought", "signature": "sig-2"},
        {"type": "model_output", "content": [{"type": "text", "text": "1,284 orders."}]},
    ],
    "usage": {"total_input_tokens": 97, "total_output_tokens": 16},
}

QUESTION: list[Message] = [UserMessage(content="Orders in 2025?")]


def complete(status: int, payload: Any, requests: list[httpx.Request] | None = None) -> LLMResponse:
    def handler(request: httpx.Request) -> httpx.Response:
        if requests is not None:
            requests.append(request)
        return httpx.Response(status, json=payload)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = GeminiAdapter(api_key="test-key", model="gemini-test", client=client)
    return asyncio.run(adapter.complete(QUESTION))


def test_sends_key_in_header_and_stateless_body() -> None:
    requests: list[httpx.Request] = []
    complete(200, TEXT_ANSWER, requests)

    sent = requests[0]
    body = json.loads(sent.content)
    assert sent.url.path == "/v1beta/interactions"
    assert sent.headers["x-goog-api-key"] == "test-key"
    assert "test-key" not in str(sent.url)
    assert body["store"] is False
    assert body["model"] == "gemini-test"


def test_parses_text_answer() -> None:
    response = complete(200, TEXT_ANSWER)

    assert response.message.content == "1,284 orders."
    assert response.message.is_final
    assert (response.usage.input_tokens, response.usage.output_tokens) == (97, 16)
    assert response.model == "gemini-test"


def test_parses_tool_call_and_keeps_raw_steps() -> None:
    response = complete(200, TOOL_CALL_ANSWER)

    assert response.message.content is None
    assert response.message.tool_calls == (
        ToolCall(id="call_42", name="count_orders", arguments={"year": 2025}),
    )
    assert response.message.provider_data is not None
    assert response.message.provider_data.provider == "gemini"
    assert response.message.provider_data.data == {"steps": TOOL_CALL_STEPS}
    assert response.usage.output_tokens == 22


def test_build_request_resends_raw_steps_and_tool_results() -> None:
    reply = complete(200, TOOL_CALL_ANSWER).message
    messages: list[Message] = [
        SystemMessage(content="You are a data analyst."),
        *QUESTION,
        reply,
        ToolMessage(
            observation=Observation(
                call_id="call_42", tool_name="count_orders", status="ok", output={"count": 1284}
            )
        ),
    ]
    tools = [ToolSpec(name="count_orders", description="Count orders")]
    body = build_request("gemini-test", messages, tools)

    assert body["system_instruction"] == "You are a data analyst."
    assert body["input"] == [
        {"type": "user_input", "content": [{"type": "text", "text": "Orders in 2025?"}]},
        *TOOL_CALL_STEPS,
        {
            "type": "function_result",
            "call_id": "call_42",
            "name": "count_orders",
            "result": '{"count": 1284}',
        },
    ]
    assert body["tools"] == [
        {
            "type": "function",
            "name": "count_orders",
            "description": "Count orders",
            "parameters": {"type": "object", "properties": {}},
        }
    ]


def test_build_request_rebuilds_messages_without_gemini_data() -> None:
    reply = AssistantMessage(tool_calls=(ToolCall(id="c1", name="list_tables"),))
    body = build_request("gemini-test", [*QUESTION, reply], [])

    assert body["input"][1:] == [
        {"type": "function_call", "id": "c1", "name": "list_tables", "arguments": {}}
    ]


def test_tool_error_is_flagged() -> None:
    error = Observation(call_id="c1", tool_name="run_sql", status="error", error="no such table")
    body = build_request("gemini-test", [ToolMessage(observation=error)], [])

    assert body["input"] == [
        {
            "type": "function_result",
            "call_id": "c1",
            "name": "run_sql",
            "result": "no such table",
            "is_error": True,
        }
    ]


def test_http_error_raises_llm_error_with_api_message() -> None:
    payload = {"error": {"message": "model is experiencing high demand", "code": "unavailable"}}
    with pytest.raises(LLMError, match="503: model is experiencing high demand"):
        complete(503, payload)


def test_empty_reply_raises_llm_error() -> None:
    payload = {"status": "incomplete", "steps": [{"type": "thought", "signature": "s"}]}
    with pytest.raises(LLMError, match="incomplete"):
        complete(200, payload)


def test_malformed_response_raises_llm_error() -> None:
    with pytest.raises(LLMError, match="Malformed"):
        complete(200, {"steps": [{"type": "function_call", "arguments": {}}]})


def test_from_env_requires_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(LLMError):
        GeminiAdapter.from_env()
