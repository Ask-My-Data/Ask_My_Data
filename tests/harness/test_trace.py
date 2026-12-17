import stat
from pathlib import Path

import pytest

from askmydata.harness.context import ContextExhaustedError
from askmydata.harness.models import (
    AssistantMessage,
    ErrorPayload,
    EventPayload,
    LLMCallPayload,
    Observation,
    SessionEndedPayload,
    SessionStartedPayload,
    TokenUsage,
    ToolCall,
    ToolCallPayload,
    UserMessage,
)
from askmydata.harness.trace import DEFAULT_TRACE_DIR, EventLog, error_payload
from askmydata.llm import LLMError
from askmydata.sql.validation import SQLValidationError

VALUE = "s3cr3t-value-from-env"
STARTED = SessionStartedPayload(agent="a", messages=())


@pytest.fixture
def trace(tmp_path: Path) -> EventLog:
    return EventLog(tmp_path / "traces", environ={"GEMINI_API_KEY": VALUE})


def text(trace: EventLog, session_id: str = "s_1") -> str:
    return (trace.directory / f"{session_id}.jsonl").read_text()


def test_a_trace_is_reloaded_as_recorded(trace: EventLog) -> None:
    call = ToolCall(id="c1", name="run_sql", arguments={"sql": "SELECT 1"})
    payloads: list[EventPayload] = [
        SessionStartedPayload(agent="sql_analyst", messages=(UserMessage(content="Orders?"),)),
        LLMCallPayload(
            model="mock",
            usage=TokenUsage(input_tokens=3),
            duration_ms=1.5,
            reply=AssistantMessage(tool_calls=(call,)),
        ),
        ToolCallPayload(
            call=call,
            observation=Observation(call_id="c1", tool_name="run_sql", status="ok", output=[1]),
            duration_ms=2,
        ),
        ErrorPayload(error_type="LLMError", message="timeout"),
        SessionEndedPayload(stop_reason="error", iterations=1),
    ]

    written = [trace.record("s_1", "sql_analyst", payload) for payload in payloads]

    assert trace.load("s_1") == written
    assert [event.payload for event in written] == payloads


def test_one_json_line_per_event_and_one_file_per_session(trace: EventLog) -> None:
    trace.record("s_1", "a", STARTED)
    trace.record("s_2", "b", STARTED)
    trace.record("s_1", "a", SessionEndedPayload(stop_reason="final_answer", iterations=1))

    assert sorted(path.name for path in trace.directory.iterdir()) == ["s_1.jsonl", "s_2.jsonl"]
    assert len(text(trace).splitlines()) == 2
    assert [event.actor for event in trace.load("s_2")] == ["b"]


def test_default_directory_is_the_ignored_one() -> None:
    assert EventLog().directory == DEFAULT_TRACE_DIR == Path("traces")
    assert "traces/" in Path(".gitignore").read_text().splitlines()


def test_traces_are_private_to_their_owner(trace: EventLog) -> None:
    trace.directory.mkdir(mode=0o755)
    (trace.directory / "s_1.jsonl").write_text("")
    (trace.directory / "s_1.jsonl").chmod(0o644)

    trace.record("s_1", "a", STARTED)

    assert stat.S_IMODE(trace.directory.stat().st_mode) == 0o700
    assert stat.S_IMODE((trace.directory / "s_1.jsonl").stat().st_mode) == 0o600


def test_symlinks_are_not_followed(trace: EventLog, tmp_path: Path) -> None:
    target = tmp_path / "elsewhere.txt"
    target.write_text("")
    trace.directory.mkdir()
    (trace.directory / "s_1.jsonl").symlink_to(target)

    with pytest.raises(OSError):
        trace.record("s_1", "a", STARTED)

    assert target.read_text() == ""


@pytest.mark.parametrize("session_id", ["", "../outside", "a/b", "s.1", "x" * 129])
def test_session_ids_cannot_choose_another_path(trace: EventLog, session_id: str) -> None:
    with pytest.raises(ValueError, match="invalid session id"):
        trace.record(session_id, "a", STARTED)

    assert not trace.directory.exists()


def test_secrets_are_masked_before_writing(trace: EventLog) -> None:
    message = UserMessage(content=f"key {VALUE} and postgresql://reader:pw123@db/askmydata")

    written = trace.record("s_1", "a", SessionStartedPayload(agent="a", messages=(message,)))

    assert VALUE not in text(trace)
    assert "pw123" not in text(trace)
    assert "postgresql://reader:[REDACTED]@db/askmydata" in text(trace)
    assert written == trace.load("s_1")[0]


def test_connection_settings_in_a_tool_error_are_masked(tmp_path: Path) -> None:
    trace = EventLog(tmp_path / "traces", environ={"PGPASSWORD": VALUE})
    error = f"connection failed: host=db user=reader password=pw456 (also {VALUE})"
    call = ToolCall(id="c1", name="run_sql", arguments={"sql": "SELECT 1"})
    observation = Observation(call_id="c1", tool_name="run_sql", status="error", error=error)

    trace.record("s_1", "a", ToolCallPayload(call=call, observation=observation, duration_ms=1))

    written = text(trace)
    assert "pw456" not in written
    assert VALUE not in written
    assert "password=[REDACTED]" in written


def test_the_envelope_is_never_masked(tmp_path: Path) -> None:
    trace = EventLog(tmp_path, environ={"DB_PASSWORD": "s_1", "OTHER_TOKEN": "2026-1"})

    event = trace.record("s_1", "agent", STARTED)

    assert (event.session_id, event.actor) == ("s_1", "agent")
    assert trace.load("s_1") == [event]


def test_an_event_broken_by_masking_is_replaced_by_an_error(trace: EventLog) -> None:
    calls = (ToolCall(id="token=a1", name="run_sql"), ToolCall(id="token=b2", name="run_sql"))
    reply = AssistantMessage(tool_calls=calls)
    payload = LLMCallPayload(model="m", usage=TokenUsage(), duration_ms=1, reply=reply)

    event = trace.record("s_1", "a", payload)

    assert event.payload == ErrorPayload(
        error_type="RedactionError", message="event dropped: masking broke it"
    )
    assert "a1" not in text(trace)


def test_only_messages_written_by_our_code_are_kept_and_shortened() -> None:
    assert error_payload(LLMError("x" * 500)) == ErrorPayload(
        error_type="LLMError", message="x" * 200, code="llm_error"
    )
    assert error_payload(ContextExhaustedError("needs 900 tokens")) == ErrorPayload(
        error_type="ContextExhaustedError", message="needs 900 tokens", code="context_exhausted"
    )
    assert error_payload(SQLValidationError("WHERE email = 'alice@example.com'")) == ErrorPayload(
        error_type="SQLValidationError", message="", code="sql_refused"
    )
    assert error_payload(RuntimeError("row: alice@example.com")) == ErrorPayload(
        error_type="RuntimeError", message="", code="internal_error"
    )


class UnprintableError(LLMError):
    def __str__(self) -> str:
        raise RuntimeError("broken")


def test_an_unprintable_error_is_recorded_without_message() -> None:
    assert error_payload(UnprintableError()) == ErrorPayload(
        error_type="UnprintableError", message="", code="llm_error"
    )
