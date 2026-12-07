import pytest

from askmydata.harness.history import InvalidHistoryError, check_history, pending_calls
from askmydata.harness.models import (
    AssistantMessage,
    Message,
    Observation,
    SystemMessage,
    ToolCall,
    ToolMessage,
    UserMessage,
)

SYSTEM = SystemMessage(content="You answer questions about data.")
QUESTION = UserMessage(content="How many orders?")
ANSWER = AssistantMessage(content="1532 orders.")


def ask(*call_ids: str) -> AssistantMessage:
    return AssistantMessage(tool_calls=tuple(ToolCall(id=i, name="run_sql") for i in call_ids))


def result(call_id: str, tool_name: str = "run_sql") -> ToolMessage:
    return ToolMessage(
        observation=Observation(call_id=call_id, tool_name=tool_name, status="ok", output=1)
    )


@pytest.mark.parametrize(
    "messages",
    [
        [],
        [QUESTION, ANSWER],
        [QUESTION, ask("c1", "c2"), result("c2"), result("c1"), ANSWER],
        # Follow-up after a turn that stopped on its tool results (max iterations).
        [QUESTION, ask("c1"), result("c1"), UserMessage(content="And in May?"), ANSWER],
    ],
)
def test_valid_histories(messages: list[Message]) -> None:
    check_history(messages)


@pytest.mark.parametrize(
    ("messages", "error"),
    [
        # The system prompt comes from the agent on every call, never from a stored session.
        ([SYSTEM], "system prompt comes from the agent"),
        ([SYSTEM, QUESTION, ANSWER], "system prompt comes from the agent"),
        ([QUESTION, SYSTEM], "system prompt comes from the agent"),
        ([QUESTION, result("c1")], "answers no open call"),
        ([QUESTION, ask("c1"), result("c2")], "answers no open call"),
        ([QUESTION, ask("c1"), result("c1"), result("c1")], "answers no open call"),
        ([QUESTION, ask("c1"), result("c1"), ANSWER, result("c1")], "answers no open call"),
        ([QUESTION, ask("c1"), result("c1", "drop_table")], "is for tool 'drop_table'"),
        ([QUESTION, ask("c1", "c2"), result("c1"), ANSWER], "calls not answered: \\['c2'\\]"),
        ([QUESTION, ask("c1")], "calls not answered at the end"),
    ],
)
def test_invalid_histories(messages: list[Message], error: str) -> None:
    with pytest.raises(InvalidHistoryError, match=error):
        check_history(messages)


def test_pending_calls() -> None:
    assert pending_calls([QUESTION, ask("c1", "c2", "c3"), result("c2")]) == [
        ToolCall(id="c1", name="run_sql"),
        ToolCall(id="c3", name="run_sql"),
    ]
    assert pending_calls([QUESTION, ask("c1"), result("c1")]) == []
    assert pending_calls([QUESTION, ANSWER]) == []
    assert pending_calls([QUESTION]) == []
    assert pending_calls([]) == []
