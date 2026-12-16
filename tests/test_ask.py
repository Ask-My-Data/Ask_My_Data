"""`ask`: a question ends with an answer or an explicit failure, never an exception (F04)."""

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from askmydata.agents import AgentError, RunContext
from askmydata.agents.supervisor import Answer, AnswerSources, StepFailedError, Supervisor
from askmydata.agents.supervisor.delegation import AgentTeam
from askmydata.ask import Failure, ask, to_failure
from askmydata.connectors import Capabilities
from askmydata.harness.models import FailurePayload, Message, ToolSpec
from askmydata.harness.trace import EventLog
from askmydata.llm import LLMConfigError, LLMResponse, LLMUnavailableError
from askmydata.llm.mock import MockAdapter

LEAK = "SELECT email FROM people WHERE email = 'alice@example.com'"


class UnusedAgent:
    """The supervisor fails while planning in these tests: no agent may run."""

    def __init__(self, name: str) -> None:
        self.name = name

    async def run(self, request: Any, context: RunContext) -> Any:
        raise AssertionError(f"{self.name} must not run")


class FailingAdapter:
    def __init__(self, error: Exception) -> None:
        self.error = error

    async def complete(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec] = (),
        max_output_tokens: int | None = None,
    ) -> LLMResponse:
        raise self.error


def supervisor(tmp_path: Path, llm: Any) -> Supervisor:
    team = AgentTeam(UnusedAgent("discovery"), UnusedAgent("sql_analyst"), UnusedAgent("validator"))
    capabilities = Capabilities(dialect="duckdb", supports_joins=True, max_rows=1000)
    return Supervisor(llm, team, lambda _: capabilities, EventLog(tmp_path / "traces", {}))


def run(target: Supervisor, context: RunContext) -> Answer | Failure:
    return asyncio.run(ask(target, "How many orders?", "ecommerce", context))


def failure_events(target: Supervisor, context: RunContext) -> list[FailurePayload]:
    events = target.trace.load(context.session_id)
    return [event.payload for event in events if isinstance(event.payload, FailurePayload)]


def test_an_unavailable_model_is_a_retryable_failure(tmp_path: Path) -> None:
    target, context = supervisor(tmp_path, FailingAdapter(LLMUnavailableError(LEAK))), RunContext()

    outcome = run(target, context)

    assert outcome == Failure(
        code="llm_unavailable",
        message="The language model is unavailable right now. Try again in a moment.",
        retryable=True,
        session_id=context.session_id,
    )
    assert failure_events(target, context) == [
        FailurePayload(
            code="llm_unavailable",
            error_type="LLMUnavailableError",
            message=outcome.message,
            retryable=True,
        )
    ]


def test_a_missing_key_tells_the_user_to_fix_the_configuration(tmp_path: Path) -> None:
    target, context = supervisor(tmp_path, FailingAdapter(LLMConfigError("no key"))), RunContext()

    outcome = run(target, context)

    assert isinstance(outcome, Failure)
    assert (outcome.code, outcome.retryable) == ("llm_config", False)
    assert "API key" in outcome.message


def test_an_unexpected_exception_is_an_internal_error_that_quotes_nothing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    target, context = supervisor(tmp_path, FailingAdapter(RuntimeError(LEAK))), RunContext()

    outcome = run(target, context)

    assert isinstance(outcome, Failure)
    assert (outcome.code, outcome.retryable) == ("internal_error", False)
    assert [event.error_type for event in failure_events(target, context)] == ["RuntimeError"]
    trace = (tmp_path / "traces" / f"{context.session_id}.jsonl").read_text()
    assert "alice" not in trace and "alice" not in outcome.message
    assert "failed because of an internal error" in caplog.text


def test_an_empty_model_script_fails_with_the_mock_error(tmp_path: Path) -> None:
    target, context = supervisor(tmp_path, MockAdapter([])), RunContext()

    outcome = run(target, context)

    assert isinstance(outcome, Failure)
    assert outcome.code == "llm_error"


class ScriptedSupervisor(Supervisor):
    def __init__(self, trace: EventLog, outcome: Answer | BaseException) -> None:
        self.trace = trace
        self.outcome = outcome

    async def answer(self, question: str, data_source: str, context: RunContext) -> Answer:
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


def test_an_answer_is_returned_as_is_and_records_no_failure(tmp_path: Path) -> None:
    answer = Answer(
        question="How many orders?",
        text="There were 1,284 orders.",
        verification="not_applicable",
        sources=AnswerSources(data_source="ecommerce"),
    )
    target, context = ScriptedSupervisor(EventLog(tmp_path, {}), answer), RunContext()

    assert run(target, context) == answer
    assert not (tmp_path / f"{context.session_id}.jsonl").exists()


def test_a_cancelled_question_is_not_turned_into_a_failure(tmp_path: Path) -> None:
    target = ScriptedSupervisor(EventLog(tmp_path, {}), asyncio.CancelledError())

    with pytest.raises(asyncio.CancelledError):
        run(target, RunContext())


def test_a_trace_that_cannot_be_written_does_not_hide_the_failure(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "file").write_text("")
    trace = EventLog(tmp_path / "file" / "traces", {})  # a directory inside a file
    target = ScriptedSupervisor(trace, AgentError("stopped (max_iterations)"))

    outcome = run(target, RunContext())

    assert isinstance(outcome, Failure) and outcome.code == "agent_failed"
    assert "Could not record the failure" in caplog.text


def test_the_failure_describes_the_deepest_of_our_errors() -> None:
    try:
        try:
            try:
                raise LLMUnavailableError("HTTP 503")
            except LLMUnavailableError as error:
                raise AgentError("the planning model call failed") from error
        except AgentError as error:
            raise StepFailedError("t1", "the agent failed") from error
    except StepFailedError as error:
        failure = to_failure(error, "s_1")

    assert (failure.code, failure.retryable) == ("llm_unavailable", True)


def test_a_cause_that_is_not_ours_is_not_followed() -> None:
    error = AgentError("stopped")
    error.__cause__ = RuntimeError(LEAK)

    assert to_failure(error, "s_1").code == "agent_failed"
