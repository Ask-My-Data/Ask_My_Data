from datetime import datetime
from typing import Any

import pytest
from pydantic import JsonValue, TypeAdapter, ValidationError

from askmydata.harness.models import (
    AssistantMessage,
    ErrorPayload,
    Event,
    EventPayload,
    LLMCallPayload,
    Message,
    Observation,
    ProviderData,
    SessionEndedPayload,
    SessionStartedPayload,
    SessionState,
    SystemMessage,
    TokenUsage,
    ToolCall,
    ToolCallPayload,
    ToolMessage,
    UserMessage,
)

# Message is a union, not a class: a TypeAdapter gives it validate/dump methods.
message_adapter: TypeAdapter[Message] = TypeAdapter(Message)

CALL = ToolCall(id="c1", name="run_sql", arguments={"query": "SELECT 1", "limit": 10})
OK = Observation(call_id="c1", tool_name="run_sql", status="ok", output=[{"n": 1, "x": None}])
FAILED = Observation(call_id="c1", tool_name="run_sql", status="error", error="no such table")

MESSAGES: list[Message] = [
    SystemMessage(content="You are a SQL analyst."),
    UserMessage(content="Combien de commandes passées en 2024 ?"),
    AssistantMessage(tool_calls=(CALL,)),
    ToolMessage(observation=OK),
    ToolMessage(observation=FAILED),
    AssistantMessage(content="There were 1532 orders."),
    AssistantMessage(content="Let me check.", tool_calls=(CALL,)),
    AssistantMessage(
        tool_calls=(CALL,),
        provider_data=ProviderData(
            provider="gemini", data={"parts": [{"thoughtSignature": "b3BhcXVl+/=="}]}
        ),
    ),
]

PAYLOADS: list[EventPayload] = [
    SessionStartedPayload(agent="sql_analyst", messages=(UserMessage(content="Orders?"),)),
    LLMCallPayload(
        model="some-model",
        usage=TokenUsage(input_tokens=812, output_tokens=45),
        duration_ms=640.5,
        reply=AssistantMessage(content="There were 1532 orders."),
    ),
    ToolCallPayload(call=CALL, observation=OK, duration_ms=35),
    ToolCallPayload(call=CALL, observation=FAILED, duration_ms=35),
    ErrorPayload(error_type="TimeoutError", message="LLM call timed out"),
    SessionEndedPayload(stop_reason="final_answer", iterations=2),
]


# --- JSON round trip ---


@pytest.mark.parametrize("message", MESSAGES, ids=lambda m: type(m).__name__)
def test_message_round_trip(message: Message) -> None:
    restored = message_adapter.validate_json(message_adapter.dump_json(message))

    assert restored == message
    assert type(restored) is type(message)


@pytest.mark.parametrize("payload", PAYLOADS, ids=lambda p: p.type)
def test_event_round_trip(payload: EventPayload) -> None:
    event = Event(session_id="s_1", actor="sql_analyst", payload=payload)

    restored = Event.model_validate_json(event.model_dump_json())

    assert restored == event
    assert type(restored.payload) is type(payload)
    assert restored.type == payload.type


def test_session_state_round_trip() -> None:
    state = SessionState(
        status="closed",
        messages=MESSAGES,
        iterations=3,
        llm_calls=3,
        tool_calls=2,
        usage=TokenUsage(input_tokens=100, output_tokens=20),
        stop_reason="final_answer",
    )

    restored = SessionState.model_validate_json(state.model_dump_json())

    assert restored == state
    assert [type(m) for m in restored.messages] == [type(m) for m in MESSAGES]


# --- Invalid payloads ---


def observation(**fields: Any) -> dict[str, Any]:
    return {"role": "tool", "observation": {"call_id": "c1", "tool_name": "t", **fields}}


# Each case pins the expected error, so it cannot pass because of an unrelated mistake.
@pytest.mark.parametrize(
    ("raw", "error"),
    [
        pytest.param({"role": "robot", "content": "hi"}, "union_tag_invalid", id="unknown-role"),
        pytest.param({"content": "hi"}, "union_tag_not_found", id="missing-role"),
        pytest.param({"role": "user"}, "missing", id="missing-content"),
        pytest.param({"role": "user", "content": ""}, "string_too_short", id="empty-content"),
        pytest.param(
            {"role": "user", "content": "hi", "mood": "happy"}, "extra_forbidden", id="extra-field"
        ),
        pytest.param(
            {"role": "assistant"}, "needs content or at least one tool call", id="empty-assistant"
        ),
        pytest.param(
            {
                "role": "assistant",
                "tool_calls": [{"id": "c1", "name": "a"}, {"id": "c1", "name": "b"}],
            },
            "duplicate tool call ids",
            id="duplicate-call-ids",
        ),
        pytest.param(
            {"role": "assistant", "tool_calls": [{"id": "", "name": "a"}]},
            "string_too_short",
            id="empty-call-id",
        ),
        pytest.param(
            {"role": "assistant", "provider_data": {"provider": "gemini", "data": {}}},
            "needs content or at least one tool call",
            id="provider-data-only",
        ),
        pytest.param(
            {"role": "assistant", "content": "hi", "provider_data": {"provider": "", "data": 1}},
            "string_too_short",
            id="empty-provider",
        ),
        pytest.param(
            observation(status="ok", error="boom"), "cannot carry an error", id="ok-with-error"
        ),
        pytest.param(
            observation(status="error"), "needs an error message", id="error-without-message"
        ),
        pytest.param(
            observation(status="error", error="boom", output=1),
            "cannot carry an output",
            id="error-with-output",
        ),
        pytest.param(observation(status="maybe"), "literal_error", id="unknown-status"),
    ],
)
def test_invalid_message_is_rejected(raw: dict[str, Any], error: str) -> None:
    with pytest.raises(ValidationError, match=error):
        message_adapter.validate_python(raw)


@pytest.mark.parametrize(
    ("payload", "error"),
    [
        pytest.param({"type": "teleport"}, "union_tag_invalid", id="unknown-type"),
        pytest.param(
            {"type": "llm_call", "model": "m", "duration_ms": 1, "usage": {"input_tokens": -1}},
            "greater_than_equal",
            id="negative-tokens",
        ),
        pytest.param(
            {"type": "llm_call", "model": "m", "duration_ms": -5, "usage": {}},
            "greater_than_equal",
            id="negative-duration",
        ),
        pytest.param(
            {"type": "llm_call", "model": "m", "duration_ms": float("inf"), "usage": {}},
            "finite_number",
            id="infinite-duration",
        ),
        pytest.param(
            {"type": "session_ended", "stop_reason": "bored", "iterations": 1},
            "literal_error",
            id="unknown-stop-reason",
        ),
        pytest.param(
            {
                "type": "tool_call",
                "call": {"id": "c1", "name": "t"},
                "observation": {"call_id": "c2", "tool_name": "t", "status": "ok"},
                "duration_ms": 1,
            },
            "does not match the tool call",
            id="mismatched-call-id",
        ),
    ],
)
def test_invalid_event_payload_is_rejected(payload: dict[str, Any], error: str) -> None:
    with pytest.raises(ValidationError, match=error):
        Event.model_validate({"session_id": "s_1", "actor": "a", "payload": payload})


def test_naive_timestamp_is_rejected() -> None:
    with pytest.raises(ValidationError, match="timezone_aware"):
        Event(
            timestamp=datetime(2026, 11, 23, 12, 0),
            session_id="s_1",
            actor="a",
            payload=SessionStartedPayload(agent="a", messages=()),
        )


@pytest.mark.parametrize("value", [float("nan"), float("inf"), [{"x": float("nan")}]])
def test_non_finite_numbers_are_rejected(value: JsonValue) -> None:
    with pytest.raises(ValidationError, match="finite_number"):
        ToolCall(id="c1", name="t", arguments={"value": value})
    with pytest.raises(ValidationError, match="finite_number"):
        Observation(call_id="c1", tool_name="t", status="ok", output=value)


def test_non_json_arguments_are_rejected() -> None:
    with pytest.raises(ValidationError, match="invalid-json-value"):
        ToolCall.model_validate({"id": "c1", "name": "t", "arguments": {"when": object()}})


def test_invalid_session_state_is_rejected() -> None:
    with pytest.raises(ValidationError, match="literal_error"):
        SessionState.model_validate({"status": "paused"})


# --- Behavior ---


def test_record_fields_cannot_be_reassigned() -> None:
    message = UserMessage(content="hi")

    with pytest.raises(ValidationError, match="frozen_instance"):
        message.content = "changed"  # type: ignore[misc]


def test_session_state_assignments_are_validated() -> None:
    state = SessionState()
    state.iterations += 1
    assert state.iterations == 1

    with pytest.raises(ValidationError, match="greater_than_equal"):
        state.iterations = -1


def test_session_ids_are_unique() -> None:
    assert SessionState().id != SessionState().id


def test_token_usage_addition() -> None:
    total = TokenUsage(input_tokens=10, output_tokens=2) + TokenUsage(input_tokens=5)

    assert total == TokenUsage(input_tokens=15, output_tokens=2)
    assert total.total_tokens == 17


def test_assistant_message_is_final_without_tool_calls() -> None:
    assert AssistantMessage(content="done").is_final
    assert not AssistantMessage(content="Let me check.", tool_calls=(CALL,)).is_final
