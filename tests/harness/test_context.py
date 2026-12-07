from collections.abc import Sequence

import pytest
from pydantic import ValidationError

from askmydata.harness.context import (
    OMITTED_OUTPUT,
    ContextExhaustedError,
    ContextLimits,
    estimate_tokens,
    fit_context,
)
from askmydata.harness.history import check_history
from askmydata.harness.models import (
    AssistantMessage,
    Message,
    Observation,
    ProviderData,
    Record,
    SystemMessage,
    ToolCall,
    ToolMessage,
    ToolSpec,
    UserMessage,
)

SYSTEM = SystemMessage(content="You answer questions about data.")
FIRST_QUESTION = UserMessage(content="How many orders?")
FIRST_ANSWER = AssistantMessage(content="1532 orders.")
QUESTION = UserMessage(content="And per country?")
BIG = "x" * 2000  # about 500 tokens


def ask(call_id: str) -> AssistantMessage:
    return AssistantMessage(
        tool_calls=(ToolCall(id=call_id, name="run_sql", arguments={"sql": "SELECT 1"}),),
        provider_data=ProviderData(provider="gemini", data={"signature": f"sig-{call_id}"}),
    )


def result(call_id: str, output: str = BIG) -> ToolMessage:
    return ToolMessage(
        observation=Observation(call_id=call_id, tool_name="run_sql", status="ok", output=output)
    )


def error(call_id: str) -> ToolMessage:
    return ToolMessage(
        observation=Observation(call_id=call_id, tool_name="run_sql", status="error", error="boom")
    )


# A finished turn, then a current turn with three tool-call groups.
HISTORY: list[Message] = [
    SYSTEM,
    FIRST_QUESTION,
    ask("a1"),
    result("a1"),
    FIRST_ANSWER,
    QUESTION,
    ask("b1"),
    result("b1"),
    ask("b2"),
    error("b2"),
    ask("b3"),
    result("b3"),
]
LATEST_GROUP = HISTORY[-2:]


def size(messages: Sequence[Record], tools: Sequence[ToolSpec] = ()) -> int:
    return sum(estimate_tokens(item) for item in [*messages, *tools])


def limits(max_tokens: int) -> ContextLimits:
    return ContextLimits(max_tokens=max_tokens, reserved_output_tokens=0)


def test_history_that_fits_is_sent_unchanged() -> None:
    view = fit_context(HISTORY, [], limits(size(HISTORY)))

    assert view == HISTORY
    assert view is not HISTORY


def test_old_outputs_are_shortened_first_oldest_first() -> None:
    # Just too big: shortening the oldest output is enough.
    view = fit_context(HISTORY, [], limits(size(HISTORY) - 1))

    assert view[3] == result("a1", OMITTED_OUTPUT)
    assert view[7] == HISTORY[7]  # the next output is kept as long as possible
    assert len(view) == len(HISTORY)


def test_latest_group_and_errors_are_never_shortened() -> None:
    shortened = [result("a1", OMITTED_OUTPUT), result("b1", OMITTED_OUTPUT)]
    budget = size(HISTORY) - size(HISTORY[3:4] + HISTORY[7:8]) + size(shortened)

    view = fit_context(HISTORY, [], limits(budget))

    assert [view[3], view[7]] == shortened
    assert view[9] == error("b2")
    assert view[-2:] == LATEST_GROUP


def test_earlier_turns_are_dropped_before_current_groups() -> None:
    shortened = list(HISTORY)
    shortened[3], shortened[7] = result("a1", OMITTED_OUTPUT), result("b1", OMITTED_OUTPUT)
    without_first_turn = [SYSTEM, *shortened[5:]]

    view = fit_context(HISTORY, [], limits(size(without_first_turn)))

    assert view == without_first_turn
    assert ask("b1") in view


@pytest.mark.parametrize("max_tokens", range(size(HISTORY), 0, -25))
def test_view_is_always_valid_and_fits(max_tokens: int) -> None:
    try:
        view = fit_context(HISTORY, [], limits(max_tokens))
    except ContextExhaustedError:
        assert max_tokens < size([SYSTEM, QUESTION, *LATEST_GROUP])
        return

    assert size(view) <= max_tokens
    assert view[0] == SYSTEM  # added by the loop, never stored in the session
    check_history(view[1:])  # no group was split
    assert QUESTION in view
    assert view[-2:] == LATEST_GROUP
    # Assistant messages are kept unchanged: same objects, with their provider data.
    for message in view:
        if isinstance(message, AssistantMessage):
            assert any(message is original for original in HISTORY)


def test_tool_specs_count_in_the_budget() -> None:
    tools = [ToolSpec(name="run_sql", description="Run a read-only SQL query. " * 50)]

    assert fit_context(HISTORY, tools, limits(size(HISTORY, tools))) == HISTORY
    with pytest.raises(ContextExhaustedError, match="budget"):
        fit_context(HISTORY, tools, limits(size(tools)))


def test_reserved_output_tokens_count_in_the_budget() -> None:
    reserve = ContextLimits(max_tokens=size(HISTORY), reserved_output_tokens=1)

    assert fit_context(HISTORY, [], reserve) != HISTORY


def test_too_long_question_raises() -> None:
    question = UserMessage(content=BIG)

    with pytest.raises(ContextExhaustedError, match="must be kept"):
        fit_context([SYSTEM, question], [], limits(size([SYSTEM])))


def test_invalid_limits_are_rejected() -> None:
    with pytest.raises(ValidationError, match="lower than max_tokens"):
        ContextLimits(max_tokens=100, reserved_output_tokens=100)
