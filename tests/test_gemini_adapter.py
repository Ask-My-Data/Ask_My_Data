import json
from typing import Any

import httpx
import pytest

from askmydata.llm import LLMError, Message, ToolCall, ToolSpec
from askmydata.llm.gemini import GeminiAdapter, build_request

TEXT_ANSWER = {
    "status": "completed",
    "model": "gemini-test",
    "steps": [
        {"type": "thought", "signature": "sig-0"},
        {"type": "model_output", "content": [{"type": "text", "text": "1,284 orders."}]},
    ],
    "usage": {"total_input_tokens": 20, "total_output_tokens": 4, "total_thought_tokens": 6},
}

TOOL_CALL_ANSWER = {
    "status": "requires_action",
    "model": "gemini-test",
    "steps": [
        {"type": "thought", "signature": "sig-1"},
        {
            "type": "function_call",
            "id": "call_42",
            "name": "count_orders",
            "arguments": {"year": 2025},
        },
    ],
    "usage": {"total_input_tokens": 63, "total_output_tokens": 17},
}


def make_adapter(status: int, payload: Any, requests: list[httpx.Request]) -> GeminiAdapter:
    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(status, json=payload)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    return GeminiAdapter(api_key="test-key", model="gemini-test", client=client)


def test_sends_key_in_header_and_parses_text() -> None:
    requests: list[httpx.Request] = []
    adapter = make_adapter(200, TEXT_ANSWER, requests)
    response = adapter.complete([Message(role="user", content="How many orders?")])

    sent = requests[0]
    assert sent.url.path == "/v1beta/interactions"
    assert sent.headers["x-goog-api-key"] == "test-key"
    assert "test-key" not in str(sent.url)
    assert json.loads(sent.content)["store"] is False
    assert response.content == "1,284 orders."
    assert response.signatures == ["sig-0"]
    assert response.usage.input_tokens == 20
    assert response.usage.output_tokens == 10
    assert response.model == "gemini-test"
    assert response.finish_reason == "completed"


def test_parses_tool_call() -> None:
    adapter = make_adapter(200, TOOL_CALL_ANSWER, [])
    response = adapter.complete([Message(role="user", content="Orders in 2025?")])

    assert response.content == ""
    assert response.tool_calls == [
        ToolCall(id="call_42", name="count_orders", arguments={"year": 2025})
    ]
    assert response.signatures == ["sig-1"]
    assert response.finish_reason == "requires_action"


def test_build_request_replays_full_conversation() -> None:
    call = ToolCall(id="call_42", name="count_orders", arguments={"year": 2025})
    messages = [
        Message(role="system", content="You are a data analyst."),
        Message(role="user", content="Orders in 2025?"),
        Message(role="assistant", tool_calls=[call], signatures=["sig-1"]),
        Message(role="tool", content="1284", tool_call_id="call_42", name="count_orders"),
    ]
    tools = [ToolSpec(name="count_orders", description="Count orders")]
    body = build_request("gemini-test", messages, tools)

    assert body["model"] == "gemini-test"
    assert body["system_instruction"] == "You are a data analyst."
    assert body["input"] == [
        {"type": "user_input", "content": [{"type": "text", "text": "Orders in 2025?"}]},
        {"type": "thought", "signature": "sig-1"},
        {
            "type": "function_call",
            "id": "call_42",
            "name": "count_orders",
            "arguments": {"year": 2025},
        },
        {"type": "function_result", "call_id": "call_42", "result": "1284", "name": "count_orders"},
    ]
    assert body["tools"] == [
        {
            "type": "function",
            "name": "count_orders",
            "description": "Count orders",
            "parameters": {"type": "object", "properties": {}},
        }
    ]
    json.dumps(body)


def test_tool_message_without_call_id_is_rejected() -> None:
    with pytest.raises(LLMError):
        build_request("gemini-test", [Message(role="tool", content="x")], [])


def test_http_error_raises_llm_error_with_api_message() -> None:
    payload = {"error": {"message": "model is experiencing high demand", "code": "unavailable"}}
    adapter = make_adapter(503, payload, [])
    with pytest.raises(LLMError, match="503: model is experiencing high demand"):
        adapter.complete([Message(role="user", content="hi")])


def test_malformed_response_raises_llm_error() -> None:
    bad: dict[str, Any] = {"steps": [{"type": "function_call", "arguments": {}}]}
    adapter = make_adapter(200, bad, [])
    with pytest.raises(LLMError, match="Malformed"):
        adapter.complete([Message(role="user", content="hi")])


def test_from_env_requires_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(LLMError):
        GeminiAdapter.from_env()
