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
    ToolSpec,
    UserMessage,
)
from askmydata.llm import (
    LLMConfigError,
    LLMError,
    LLMOutputLimitError,
    LLMResponse,
    LLMResponseError,
    LLMUnavailableError,
)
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


def complete(
    status: int,
    payload: Any,
    requests: list[httpx.Request] | None = None,
    max_output_tokens: int | None = None,
) -> LLMResponse:
    def handler(request: httpx.Request) -> httpx.Response:
        if requests is not None:
            requests.append(request)
        return httpx.Response(status, json=payload)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = GeminiAdapter(api_key="test-key", model="gemini-test", client=client)
    return asyncio.run(adapter.complete(QUESTION, max_output_tokens=max_output_tokens))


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


def test_sends_the_output_token_limit_in_the_body() -> None:
    requests: list[httpx.Request] = []
    complete(200, TEXT_ANSWER, requests, max_output_tokens=4096)

    body = json.loads(requests[0].content)
    assert body["generation_config"] == {"max_output_tokens": 4096}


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


def test_build_request_caps_the_output_tokens_when_asked() -> None:
    assert build_request("gemini-test", QUESTION, [], max_output_tokens=2048)[
        "generation_config"
    ] == {"max_output_tokens": 2048}
    assert "generation_config" not in build_request("gemini-test", QUESTION, [])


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


def test_empty_completed_reply_raises_llm_error() -> None:
    with pytest.raises(LLMError, match="no text and no tool call"):
        complete(200, {**TEXT_ANSWER, "steps": []})


def test_an_incomplete_reply_is_an_output_limit_error_that_is_not_retried() -> None:
    with pytest.raises(LLMOutputLimitError, match=r"incomplete\): the reply may have reached"):
        complete(200, {**TEXT_ANSWER, "status": "incomplete"}, max_output_tokens=20)

    assert not LLMOutputLimitError.retryable
    assert issubclass(LLMOutputLimitError, LLMResponseError)


def test_other_unfinished_statuses_do_not_mention_the_token_limit() -> None:
    with pytest.raises(LLMError) as raised:
        complete(200, {**TEXT_ANSWER, "status": "failed"})

    assert type(raised.value) is LLMResponseError
    assert "output token limit" not in str(raised.value)


@pytest.mark.parametrize("status", ["incomplete", "failed", "requires_continuation", None])
def test_unfinished_reply_with_text_raises_llm_error(status: str | None) -> None:
    with pytest.raises(LLMError, match=f"status: {status}"):
        complete(200, {**TEXT_ANSWER, "status": status})


@pytest.mark.parametrize("usage", [None, {}, {"total_input_tokens": 97}])
def test_invalid_usage_raises_llm_error(usage: dict[str, int] | None) -> None:
    with pytest.raises(LLMError, match="Malformed"):
        complete(200, {**TEXT_ANSWER, "usage": usage})


def test_missing_usage_raises_llm_error() -> None:
    payload = {key: value for key, value in TEXT_ANSWER.items() if key != "usage"}
    with pytest.raises(LLMError, match="Malformed"):
        complete(200, payload)


def test_malformed_response_raises_llm_error() -> None:
    steps = [{"type": "function_call", "arguments": {}}]
    with pytest.raises(LLMError, match="Malformed"):
        complete(200, {**TOOL_CALL_ANSWER, "steps": steps})


@pytest.mark.parametrize("payload", [[], None, "text"])
def test_reply_that_is_not_an_object_raises_llm_error(payload: Any) -> None:
    with pytest.raises(LLMError, match="Malformed"):
        complete(200, payload)


def test_request_error_hides_the_original_message() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("secret details")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = GeminiAdapter(api_key="test-key", client=client)
    with pytest.raises(LLMError) as caught:
        asyncio.run(adapter.complete(QUESTION))
    assert str(caught.value) == "Gemini request failed: ReadTimeout"


def test_api_key_whitespace_is_removed() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=TEXT_ANSWER)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    asyncio.run(GeminiAdapter(api_key=" test-key\n", client=client).complete(QUESTION))
    assert requests[0].headers["x-goog-api-key"] == "test-key"


@pytest.mark.parametrize("key", ["", " \n", "secret\nkey", "secret-é"])
def test_invalid_api_key_is_rejected_without_being_shown(key: str) -> None:
    with pytest.raises(LLMError) as caught:
        GeminiAdapter(api_key=key)
    assert str(caught.value) == "The Gemini API key is empty or contains invalid characters"


def test_from_env_requires_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(LLMError):
        GeminiAdapter.from_env()


def test_raw_error_bodies_are_never_quoted() -> None:
    with pytest.raises(LLMError) as caught:
        complete(502, "<html>row: alice@example.com</html>")

    assert str(caught.value) == "Gemini returned HTTP 502: no error message"


def test_api_error_messages_are_shortened() -> None:
    with pytest.raises(LLMError) as caught:
        complete(503, {"error": {"message": "x" * 1000}})

    assert len(str(caught.value)) < 250


def test_malformed_responses_are_described_without_their_content() -> None:
    step = {"type": "function_call", "id": "c1", "name": "run_sql"}
    steps = [
        {**step, "arguments": {"email": "alice@example.com"}},
        {**step, "arguments": {"email": "bob@example.com"}},
    ]

    with pytest.raises(LLMError, match="Malformed") as caught:
        complete(200, {**TOOL_CALL_ANSWER, "steps": steps})

    assert "example.com" not in str(caught.value)


# --- Error types (docs/errors.md) ---


@pytest.mark.parametrize(
    ("status", "error_type"),
    [
        (429, LLMUnavailableError),
        (500, LLMUnavailableError),
        (503, LLMUnavailableError),
        (401, LLMConfigError),
        (403, LLMConfigError),
        (404, LLMConfigError),
        (400, LLMError),
    ],
)
def test_http_errors_are_typed_by_status(status: int, error_type: type[LLMError]) -> None:
    with pytest.raises(LLMError) as caught:
        complete(status, {"error": {"message": "nope"}})

    assert type(caught.value) is error_type


def test_only_overload_and_network_errors_are_retryable() -> None:
    assert LLMUnavailableError.retryable and LLMResponseError.retryable
    assert not LLMConfigError.retryable and not LLMError.retryable


def test_network_errors_are_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with pytest.raises(LLMUnavailableError):
        asyncio.run(GeminiAdapter(api_key="test-key", client=client).complete(QUESTION))


@pytest.mark.parametrize(
    "payload",
    [
        {"status": "incomplete", "steps": []},
        {"status": "completed", "steps": [], "usage": {}},
        {"status": "completed"},
    ],
)
def test_unusable_replies_are_response_errors(payload: dict[str, Any]) -> None:
    with pytest.raises(LLMResponseError):
        complete(200, payload)


def test_missing_or_invalid_keys_are_config_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(LLMConfigError):
        GeminiAdapter.from_env()
    with pytest.raises(LLMConfigError):
        GeminiAdapter(api_key="secret\nkey")
