import pytest
from pydantic import ValidationError

from askmydata.harness.models import (
    SessionState,
    SessionStateError,
    StopReason,
    TokenUsage,
    UserMessage,
)


def finished_turn(reason: StopReason = "final_answer") -> SessionState:
    state = SessionState()
    state.start_turn("How many orders?")
    state.iterations, state.tool_calls, state.llm_calls = 3, 2, 3
    state.usage = TokenUsage(input_tokens=100, output_tokens=10)
    state.finish(reason)
    return state


# --- Turns ---


def test_start_turn_adds_the_question() -> None:
    state = SessionState()

    state.start_turn("How many orders?")

    assert state.messages == [UserMessage(content="How many orders?")]
    assert (state.turn, state.in_turn, state.stop_reason) == (1, True, None)


@pytest.mark.parametrize("reason", ["final_answer", "max_iterations", "context_exhausted", "error"])
def test_follow_up_resets_turn_counters_and_keeps_session_totals(reason: StopReason) -> None:
    state = finished_turn(reason)

    state.start_turn("And last month?")

    assert (state.turn, state.stop_reason, state.iterations, state.tool_calls) == (2, None, 0, 0)
    assert (state.llm_calls, state.usage.total_tokens) == (3, 110)
    assert [m.role for m in state.messages] == ["user", "user"]


def test_cannot_start_a_turn_during_a_turn() -> None:
    state = SessionState()
    state.start_turn("How many orders?")

    with pytest.raises(SessionStateError, match="has not finished"):
        state.start_turn("And last month?")

    assert (state.turn, len(state.messages)) == (1, 1)


def test_empty_question_changes_nothing() -> None:
    state = finished_turn()

    with pytest.raises(ValidationError):
        state.start_turn("")

    assert (state.turn, state.stop_reason, len(state.messages)) == (1, "final_answer", 1)


def test_finish_twice_is_refused() -> None:
    state = finished_turn()

    with pytest.raises(SessionStateError, match="already finished"):
        state.finish("error")

    assert state.stop_reason == "final_answer"


# --- Closing ---


def test_closed_session_accepts_no_new_turn() -> None:
    state = finished_turn()
    state.close()

    with pytest.raises(SessionStateError, match="closed"):
        state.start_turn("And last month?")
    with pytest.raises(SessionStateError, match="closed"):
        state.finish("error")

    state.close()  # closing again does nothing
    assert (state.status, state.turn) == ("closed", 1)


def test_session_without_questions_can_be_closed() -> None:
    state = SessionState()
    state.close()
    assert state.status == "closed"


def test_cannot_close_during_a_turn() -> None:
    state = SessionState()
    state.start_turn("How many orders?")

    with pytest.raises(SessionStateError, match="during a turn"):
        state.close()

    assert state.status == "active"


def test_session_closed_during_a_turn_is_rejected_when_loaded() -> None:
    data = {"status": "closed", "turn": 1, "messages": [{"role": "user", "content": "Hi"}]}

    with pytest.raises(ValidationError, match="closed during a turn"):
        SessionState.model_validate(data)
