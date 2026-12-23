import ast
import asyncio
from pathlib import Path
from typing import Any

import pytest
from pydantic import JsonValue

from askmydata.agents import AgentError, RunContext
from askmydata.agents.contracts import (
    BusinessDefinition,
    DataContext,
    DiscoveryInput,
    DiscoveryOutput,
    ExecutedQuery,
    SQLAnalystInput,
    SQLAnalystOutput,
    ValidatorInput,
    ValidatorOutput,
)
from askmydata.agents.supervisor import (
    AgentTeam,
    DelegationDepthError,
    DelegationLimits,
    Delegator,
    Plan,
    ResultRejectedError,
    StepFailedError,
    StepOutput,
    SubTask,
)
from askmydata.agents.supervisor.delegation import merge_contexts
from askmydata.connectors import Capabilities, Column, QueryResult, Table
from askmydata.harness.models import (
    ArbitrationPayload,
    DelegationEndedPayload,
    DelegationStartedPayload,
    ErrorPayload,
    Event,
    StepStatusPayload,
)
from askmydata.harness.trace import EventLog
from askmydata.llm import LLMConfigError, LLMOutputLimitError, LLMUnavailableError

QUESTION = "Compare the average order value of web and mobile orders in 2025."
CAPABILITIES = Capabilities(dialect="duckdb", supports_joins=True, max_rows=1000)
ORDERS = Table(name="ecommerce.orders", columns=(Column(name="amount", data_type="DOUBLE"),))


def step(step_id: str, agent: str, task: str, *depends_on: str) -> dict[str, Any]:
    return {
        "id": step_id,
        "agent": agent,
        "task": task,
        "reason": f"Reason for {step_id}.",
        "depends_on": depends_on,
    }


SIMPLE = Plan.model_validate(
    {
        "steps": [
            step("t1", "discovery", "Find the orders table."),
            step("t2", "sql_analyst", "Count delivered orders in 2025.", "t1"),
            step("t3", "validator", "Check the count.", "t2"),
        ]
    }
)

COMPARISON = Plan.model_validate(
    {
        "steps": [
            step("t1", "discovery", "Find the orders table."),
            step("t2", "sql_analyst", "Average web order value.", "t1"),
            step("t3", "sql_analyst", "Average mobile order value.", "t1"),
            step("t4", "validator", "Check the web average.", "t2"),
            step("t5", "validator", "Check the mobile average.", "t3"),
        ]
    }
)


class Team:
    """Fake agents that follow the `Agent` interface and record what they receive."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, Any, RunContext]] = []
        self.running = 0
        self.most_running = 0
        self.sources: dict[str, str] = {}  # discovery task -> data source found
        # Keyed by (agent, task): the error to raise, an event to wait for, an event to set.
        self.failing: dict[tuple[str, str], BaseException] = {}
        # Errors raised by the next runs only, in order; later runs succeed.
        self.flaky: dict[tuple[str, str], list[BaseException]] = {}
        # Verdicts of the next checks of a task, in order; later checks are valid.
        self.verdicts: dict[str, list[str]] = {}
        self.failing_reruns: set[str] = set()  # SQL tasks whose reruns (with feedback) fail
        self.blocked_reruns: dict[str, asyncio.Event] = {}  # SQL tasks whose reruns wait
        self.blocked: dict[tuple[str, str], asyncio.Event] = {}
        self.started: dict[tuple[str, str], asyncio.Event] = {}

    def agents(self) -> AgentTeam:
        return AgentTeam(
            discovery=FakeAgent("discovery", self, self._discover),
            sql_analyst=FakeAgent("sql_analyst", self, self._analyse),
            validator=FakeAgent("validator", self, self._validate),
        )

    def inputs(self, agent: str) -> list[Any]:
        return [request for name, request, _ in self.calls if name == agent]

    async def _discover(self, request: DiscoveryInput) -> DiscoveryOutput:
        source = self.sources.get(request.question, "ecommerce")
        return DiscoveryOutput(context=DataContext(data_source=source, tables=(ORDERS,)))

    async def _analyse(self, request: SQLAnalystInput) -> SQLAnalystOutput:
        result = QueryResult(columns=("value",), rows=((42,),))
        query = ExecutedQuery(sql=f"SELECT 42 -- {request.task}", result=result)
        if request.feedback and request.task in self.blocked_reruns:
            await self.blocked_reruns[request.task].wait()
        if request.feedback and request.task in self.failing_reruns:
            raise AgentError("max_iterations")
        revised = " (revised)" if request.feedback else ""
        return SQLAnalystOutput(query=query, analysis=f"Result of {request.task}{revised}")

    async def _validate(self, request: ValidatorInput) -> ValidatorOutput:
        planned = self.verdicts.get(request.task)
        verdict: Any = planned.pop(0) if planned else "valid"
        return ValidatorOutput(verdict=verdict, reasons=(f"{request.task} is {verdict}.",))


class FakeAgent:
    def __init__(self, name: str, team: Team, answer: Any) -> None:
        self._name = name
        self.team = team
        self.answer = answer

    @property
    def name(self) -> str:
        return self._name

    async def run(self, request: Any, context: RunContext) -> Any:
        team = self.team
        key = (self._name, getattr(request, "task", None) or request.question)
        team.calls.append((self._name, request, context))
        team.running += 1
        team.most_running = max(team.most_running, team.running)
        try:
            if key in team.started:
                team.started[key].set()
            if key in team.blocked:
                await team.blocked[key].wait()
            await asyncio.sleep(0)  # lets other steps start
            if key in team.failing:
                raise team.failing[key]
            if team.flaky.get(key):
                raise team.flaky[key].pop(0)
            return await self.answer(request)
        finally:
            team.running -= 1


def capabilities_for(source: str) -> Capabilities:
    if source != "ecommerce":
        raise KeyError(source)
    return CAPABILITIES


class Scenario:
    def __init__(self, tmp_path: Path, limits: DelegationLimits | None = None) -> None:
        self.team = Team()
        self.trace = EventLog(tmp_path / "traces", {})
        self.delegator = Delegator(self.team.agents(), capabilities_for, self.trace, limits)
        self.context = RunContext()  # the user's session

    def run(
        self, plan: Plan, context: RunContext | None = None, data_source: str = "ecommerce"
    ) -> dict[str, StepOutput]:
        run = self.delegator.run(plan, QUESTION, data_source, context or self.context)
        return asyncio.run(run)

    def events(self) -> list[Event]:
        return self.trace.load(self.context.session_id)

    def payloads[T](self, kind: type[T]) -> list[T]:
        return [e.payload for e in self.events() if isinstance(e.payload, kind)]

    def history(self, step_id: str) -> list[tuple[str, int]]:
        """The statuses of a step, in order, with the attempt each was recorded at."""
        return [
            (p.status, p.attempt) for p in self.payloads(StepStatusPayload) if p.step_id == step_id
        ]

    def final_statuses(self) -> dict[str, str]:
        return {p.step_id: p.status for p in self.payloads(StepStatusPayload)}

    def decisions(self) -> list[tuple[str, str, str, str | None, str | None]]:
        return [
            (a.step_id, a.cause, a.decision, a.target_step_id, a.limit)
            for a in self.payloads(ArbitrationPayload)
        ]


# --- Running a plan ---


def test_every_step_is_run_by_its_agent(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path)

    outputs = scenario.run(SIMPLE)

    assert [name for name, _, _ in scenario.team.calls] == ["discovery", "sql_analyst", "validator"]
    assert list(outputs) == ["t1", "t2", "t3"]
    assert isinstance(outputs["t1"], DiscoveryOutput)
    assert isinstance(outputs["t2"], SQLAnalystOutput)
    assert outputs["t3"] == ValidatorOutput(
        verdict="valid", reasons=("Count delivered orders in 2025. is valid.",)
    )


def test_inputs_are_built_from_the_outputs_of_dependencies(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path)

    outputs = scenario.run(SIMPLE)

    [discovery] = scenario.team.inputs("discovery")
    assert discovery == DiscoveryInput(question="Find the orders table.")
    [analysis] = scenario.team.inputs("sql_analyst")
    assert analysis == SQLAnalystInput(
        task="Count delivered orders in 2025.",
        context=DataContext(data_source="ecommerce", tables=(ORDERS,)),
        capabilities=CAPABILITIES,
    )
    [check] = scenario.team.inputs("validator")
    result = outputs["t2"]
    assert isinstance(result, SQLAnalystOutput)
    # The validator checks the analyst's task against the user's question.
    assert check == ValidatorInput(
        question=QUESTION,
        task="Count delivered orders in 2025.",
        context=analysis.context,
        query=result.query,
        analysis=result.analysis,
    )


def test_independent_steps_run_at_the_same_time(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path)

    scenario.run(COMPARISON)

    assert scenario.team.most_running == 2


def test_a_step_starts_as_soon_as_its_own_dependencies_are_done(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path)
    # The mobile average only finishes once the web average is being checked. Running the plan
    # in waves (t4 after both t2 and t3) would wait forever.
    web_checked = asyncio.Event()
    scenario.team.blocked["sql_analyst", "Average mobile order value."] = web_checked
    scenario.team.started["validator", "Average web order value."] = web_checked

    async def run() -> dict[str, StepOutput]:
        return await asyncio.wait_for(
            scenario.delegator.run(COMPARISON, QUESTION, "ecommerce", scenario.context), 2
        )

    assert list(asyncio.run(run())) == ["t1", "t2", "t3", "t4", "t5"]


def test_parallel_agents_are_limited(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path, DelegationLimits(max_parallel=1))

    scenario.run(COMPARISON)

    assert scenario.team.most_running == 1


# --- Trace ---


def test_every_delegation_is_in_the_trace_with_agent_input_and_reason(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path)

    outputs = scenario.run(SIMPLE)

    events = [e for e in scenario.events() if e.type.startswith("delegation_")]
    assert [event.type for event in events] == ["delegation_started", "delegation_ended"] * 3
    assert {event.actor for event in events} == {"supervisor"}
    started = scenario.payloads(DelegationStartedPayload)
    assert [(s.step_id, s.agent, s.reason, s.depth, s.attempt) for s in started] == [
        ("t1", "discovery", "Reason for t1.", 1, 1),
        ("t2", "sql_analyst", "Reason for t2.", 1, 1),
        ("t3", "validator", "Reason for t3.", 1, 1),
    ]
    inputs = [request.model_dump(mode="json") for _, request, _ in scenario.team.calls]
    # The validator's input holds query rows, which are summarized (next test).
    assert [s.input for s in started][:2] == inputs[:2]
    ended = scenario.payloads(DelegationEndedPayload)
    assert [(e.step_id, e.status, e.error_type) for e in ended] == [
        ("t1", "done", None),
        ("t2", "done", None),
        ("t3", "done", None),
    ]
    # Same for the SQL Analyst's output.
    expected = [outputs[step_id].model_dump(mode="json") for step_id in ("t1", "t3")]
    assert [e.output for e in ended][::2] == expected


def query_result(record: dict[str, JsonValue] | None) -> Any:
    assert record is not None
    query: Any = record["query"]
    return query["result"]


def test_query_rows_are_replaced_by_their_count_in_delegation_events(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path)

    outputs = scenario.run(SIMPLE)

    # The rows stay in the trace once: in the SQL Analyst's tool call, in its own session.
    summary = {"columns": ["value"], "truncated": False, "row_count": 1}
    started = {s.step_id: s for s in scenario.payloads(DelegationStartedPayload)}
    ended = {e.step_id: e for e in scenario.payloads(DelegationEndedPayload)}
    assert query_result(ended["t2"].output) == summary
    assert query_result(started["t3"].input) == summary
    # Agents still receive the rows.
    [check] = scenario.team.inputs("validator")
    result = outputs["t2"]
    assert isinstance(result, SQLAnalystOutput)
    assert check.query == result.query


def test_each_agent_runs_in_its_own_session_linked_to_the_user_session(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path)

    scenario.run(SIMPLE)

    contexts = [context for _, _, context in scenario.team.calls]
    started = scenario.payloads(DelegationStartedPayload)
    assert [s.child_session_id for s in started] == [c.session_id for c in contexts]
    assert len({c.session_id for c in contexts}) == 3
    assert {(c.parent_session_id, c.depth) for c in contexts} == {(scenario.context.session_id, 1)}


# --- Failures ---


def test_a_failing_agent_stops_the_run_explicitly(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path)
    scenario.team.failing["sql_analyst", "Average web order value."] = AgentError("max_iterations")

    with pytest.raises(StepFailedError, match="step 't2' failed: max_iterations") as error:
        scenario.run(COMPARISON)

    assert error.value.step_id == "t2"
    ended = {e.step_id: e for e in scenario.payloads(DelegationEndedPayload)}
    assert (ended["t2"].status, ended["t2"].error_type) == ("failed", "AgentError")
    assert ended["t3"].status in {"done", "cancelled"}  # it ran alongside t2
    assert "t4" not in ended  # its dependency failed, so it never started


def test_a_running_step_is_cancelled_when_another_fails(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path)
    scenario.team.failing["sql_analyst", "Average web order value."] = AgentError("max_iterations")
    scenario.team.blocked["sql_analyst", "Average mobile order value."] = asyncio.Event()  # never

    with pytest.raises(StepFailedError):
        scenario.run(COMPARISON)

    ended = {e.step_id: e.status for e in scenario.payloads(DelegationEndedPayload)}
    assert ended == {"t1": "done", "t2": "failed", "t3": "cancelled"}


def test_an_unexpected_error_is_recorded_and_raised_without_retry(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path)
    scenario.team.failing["discovery", "Find the orders table."] = RuntimeError("bug")

    with pytest.raises(RuntimeError, match="bug"):
        scenario.run(SIMPLE)

    [ended] = scenario.payloads(DelegationEndedPayload)
    assert (ended.status, ended.error_type) == ("failed", "RuntimeError")
    # A bug is not retried: retrying would hide it.
    assert scenario.decisions() == [("t1", "unexpected_error", "fail", None, None)]
    assert scenario.final_statuses() == {"t1": "failed", "t2": "cancelled", "t3": "cancelled"}


def test_discovery_steps_on_different_sources_cannot_feed_one_query(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path)
    scenario.team.sources["Find the HR tables."] = "hr"
    plan = Plan.model_validate(
        {
            "steps": [
                step("t1", "discovery", "Find the orders table."),
                step("t2", "discovery", "Find the HR tables."),
                step("t3", "sql_analyst", "Join them.", "t1", "t2"),
                step("t4", "validator", "Check the join.", "t3"),
            ]
        }
    )

    with pytest.raises(StepFailedError, match="different data sources: \\['ecommerce', 'hr'\\]"):
        scenario.run(plan)

    assert scenario.team.inputs("sql_analyst") == []
    [error] = scenario.payloads(ErrorPayload)
    assert error.error_type == "StepFailedError"
    # The same inputs would fail the same way: no retry.
    assert scenario.decisions() == [("t3", "input_error", "fail", None, None)]


def test_sql_never_runs_on_another_source_than_the_one_asked_about(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path)  # discovery finds "ecommerce"

    with pytest.raises(
        StepFailedError,
        match="found the data source 'ecommerce', but the question is about 'hr'",
    ):
        scenario.run(SIMPLE, data_source="hr")

    assert scenario.team.inputs("sql_analyst") == []
    [error] = scenario.payloads(ErrorPayload)
    assert error.error_type == "StepFailedError"


def test_an_unknown_data_source_fails_the_step(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path)
    scenario.team.sources["Find the orders table."] = "sales"

    with pytest.raises(StepFailedError, match="unknown data source 'sales'"):
        scenario.run(SIMPLE, data_source="sales")


# --- Status tracking ---


def test_every_step_goes_from_pending_to_running_to_done(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path)

    scenario.run(SIMPLE)

    for step_id in ("t1", "t2", "t3"):
        assert scenario.history(step_id) == [("pending", 0), ("running", 1), ("done", 1)]
    # Every step is pending before the first one runs.
    statuses = scenario.payloads(StepStatusPayload)
    assert [p.status for p in statuses[:3]] == ["pending"] * 3
    assert scenario.decisions() == []


def test_a_running_step_is_marked_running_until_its_agent_returns(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path)
    release = asyncio.Event()
    started = asyncio.Event()
    scenario.team.blocked["sql_analyst", "Count delivered orders in 2025."] = release
    scenario.team.started["sql_analyst", "Count delivered orders in 2025."] = started

    async def run() -> dict[str, str]:
        task = asyncio.create_task(
            scenario.delegator.run(SIMPLE, QUESTION, "ecommerce", scenario.context)
        )
        await started.wait()
        snapshot = scenario.final_statuses()
        release.set()
        await task
        return snapshot

    assert asyncio.run(run()) == {"t1": "done", "t2": "running", "t3": "pending"}


def test_steps_stopped_by_a_failure_end_cancelled(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path, DelegationLimits(max_runs_per_input=1))
    scenario.team.failing["sql_analyst", "Average web order value."] = AgentError("max_iterations")
    scenario.team.blocked["sql_analyst", "Average mobile order value."] = asyncio.Event()  # never

    with pytest.raises(StepFailedError):
        scenario.run(COMPARISON)

    # No step is left pending or running: the run ends in a known state.
    assert scenario.final_statuses() == {
        "t1": "done",
        "t2": "failed",
        "t3": "cancelled",  # was running
        "t4": "cancelled",  # never started
        "t5": "cancelled",
    }


# --- Arbitration: agent failures ---


def test_a_failing_agent_is_retried_once(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path)
    key = ("sql_analyst", "Count delivered orders in 2025.")
    scenario.team.flaky[key] = [AgentError("model call failed")]

    outputs = scenario.run(SIMPLE)

    assert isinstance(outputs["t3"], ValidatorOutput)
    assert len(scenario.team.inputs("sql_analyst")) == 2
    assert scenario.decisions() == [("t2", "agent_error", "retry", "t2", None)]
    [decision] = scenario.payloads(ArbitrationPayload)
    assert (decision.attempt, decision.error_type) == (1, "AgentError")
    assert scenario.history("t2") == [
        ("pending", 0),
        ("running", 1),
        ("running", 2),
        ("done", 2),
    ]
    ended = [(e.attempt, e.status) for e in scenario.payloads(DelegationEndedPayload)]
    assert (1, "failed") in ended and (2, "done") in ended


def test_a_step_that_keeps_failing_fails_the_run_explicitly(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path)
    scenario.team.failing["sql_analyst", "Average web order value."] = AgentError("max_iterations")

    with pytest.raises(StepFailedError, match="step 't2' failed: max_iterations") as error:
        scenario.run(COMPARISON)

    assert error.value.step_id == "t2"
    web = [r for r in scenario.team.inputs("sql_analyst") if r.task == "Average web order value."]
    assert len(web) == 2  # max_runs_per_input
    assert scenario.decisions() == [
        ("t2", "agent_error", "retry", "t2", None),
        ("t2", "agent_error", "fail", None, "max_runs_per_input"),
    ]
    [failure] = scenario.payloads(ErrorPayload)
    assert failure.error_type == "StepFailedError"
    assert scenario.final_statuses()["t2"] == "failed"
    assert "t4" not in {e.step_id for e in scenario.payloads(DelegationEndedPayload)}


def failed_from(cause: Exception) -> AgentError:
    """An `AgentError` raised from `cause`, as agents wrap the errors they cannot handle."""
    try:
        raise AgentError("the model call failed") from cause
    except AgentError as error:
        return error


@pytest.mark.parametrize(
    "cause",
    [LLMConfigError("missing key"), LLMOutputLimitError("cut off")],
    ids=lambda e: type(e).__name__,
)
def test_a_step_whose_root_cause_is_not_retryable_runs_once(
    tmp_path: Path, cause: Exception
) -> None:
    scenario = Scenario(tmp_path)
    scenario.team.failing["sql_analyst", "Count delivered orders in 2025."] = failed_from(cause)

    with pytest.raises(StepFailedError):
        scenario.run(SIMPLE)

    assert len(scenario.team.inputs("sql_analyst")) == 1
    assert scenario.decisions() == [("t2", "agent_error", "fail", None, None)]
    [decision] = scenario.payloads(ArbitrationPayload)
    assert decision.error_type == type(cause).__name__  # the root cause explains the decision


def test_a_step_whose_root_cause_is_retryable_runs_again(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path)
    key = ("sql_analyst", "Count delivered orders in 2025.")
    scenario.team.flaky[key] = [failed_from(LLMUnavailableError("HTTP 503"))]

    scenario.run(SIMPLE)

    assert len(scenario.team.inputs("sql_analyst")) == 2
    assert scenario.decisions() == [("t2", "agent_error", "retry", "t2", None)]


def test_the_retry_budget_of_the_run_is_shared_by_every_step(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path, DelegationLimits(max_runs_per_input=3, max_retries=1))
    scenario.team.flaky["sql_analyst", "Average web order value."] = [AgentError("a")]
    scenario.team.blocked["sql_analyst", "Average mobile order value."] = asyncio.Event()
    scenario.team.failing["discovery", "Find the orders table."] = AgentError("b")

    with pytest.raises(StepFailedError, match="step 't1' failed"):
        scenario.run(COMPARISON)

    # t1 used the only retry, so its second failure ends the run before max_runs_per_input.
    assert scenario.decisions() == [
        ("t1", "agent_error", "retry", "t1", None),
        ("t1", "agent_error", "fail", None, "max_retries"),
    ]
    assert len(scenario.team.inputs("discovery")) == 2


def test_no_retry_when_the_budget_is_zero(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path, DelegationLimits(max_retries=0))
    scenario.team.flaky["discovery", "Find the orders table."] = [AgentError("once")]

    with pytest.raises(StepFailedError):
        scenario.run(SIMPLE)

    assert len(scenario.team.inputs("discovery")) == 1
    assert scenario.decisions() == [("t1", "agent_error", "fail", None, "max_retries")]


# --- Arbitration: rejected results ---


def test_a_rejected_result_is_rerun_with_the_validator_reasons(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path)
    task = "Count delivered orders in 2025."
    scenario.team.verdicts[task] = ["invalid"]

    outputs = scenario.run(SIMPLE)

    first, second = scenario.team.inputs("sql_analyst")
    assert first.feedback == ()
    assert second == first.model_copy(update={"feedback": (f"{task} is invalid.",)})
    # The outputs hold the revised result and the verdict on it.
    result = outputs["t2"]
    assert isinstance(result, SQLAnalystOutput)
    assert result.analysis == f"Result of {task} (revised)"
    last_check = scenario.team.inputs("validator")[-1]
    assert last_check.analysis == result.analysis
    assert outputs["t3"] == ValidatorOutput(verdict="valid", reasons=(f"{task} is valid.",))

    assert scenario.decisions() == [("t3", "rejected_by_validator", "rerun_step", "t2", None)]
    [decision] = scenario.payloads(ArbitrationPayload)
    assert decision.reasons == (f"{task} is invalid.",)
    assert scenario.history("t2") == [("pending", 0), ("running", 1), ("done", 1)] + [
        ("running", 2),
        ("done", 2),
    ]
    assert scenario.history("t3") == [
        ("pending", 0),
        ("running", 1),
        ("pending", 1),  # waits for the revised result
        ("running", 2),
        ("done", 2),
    ]


def test_a_result_still_rejected_after_the_last_round_fails_the_run(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path)
    task = "Count delivered orders in 2025."
    scenario.team.verdicts[task] = ["invalid", "invalid"]

    with pytest.raises(ResultRejectedError) as error:
        scenario.run(SIMPLE)

    assert (error.value.step_id, error.value.checked_step_id) == ("t3", "t2")
    assert error.value.reasons == (f"{task} is invalid.",)
    # The reasons are written by a model: they are in the trace, not in the error message.
    assert task not in str(error.value)
    assert len(scenario.team.inputs("sql_analyst")) == 2
    assert len(scenario.team.inputs("validator")) == 2
    assert scenario.decisions() == [
        ("t3", "rejected_by_validator", "rerun_step", "t2", None),
        ("t3", "rejected_by_validator", "fail", "t2", "max_validation_rounds"),
    ]
    [failure] = scenario.payloads(ErrorPayload)
    assert failure.error_type == "ResultRejectedError"
    assert scenario.final_statuses() == {"t1": "done", "t2": "done", "t3": "failed"}


def test_a_rejection_without_retry_budget_fails_at_once(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path, DelegationLimits(max_retries=0))
    scenario.team.verdicts["Count delivered orders in 2025."] = ["invalid"]

    with pytest.raises(ResultRejectedError, match="after 1 round"):
        scenario.run(SIMPLE)

    assert len(scenario.team.inputs("sql_analyst")) == 1
    assert scenario.decisions() == [
        ("t3", "rejected_by_validator", "fail", "t2", "max_retries"),
    ]


def test_an_uncertain_verdict_is_returned_as_is(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path)
    scenario.team.verdicts["Count delivered orders in 2025."] = ["uncertain"]

    outputs = scenario.run(SIMPLE)

    # Not rerun: the answer is flagged as unverified when it is built (#15).
    check = outputs["t3"]
    assert isinstance(check, ValidatorOutput)
    assert check.verdict == "uncertain"
    assert len(scenario.team.inputs("sql_analyst")) == 1
    assert scenario.decisions() == []


def test_a_rerun_stopped_by_another_failure_ends_cancelled(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path, DelegationLimits(max_runs_per_input=1))
    web = "Average web order value."
    scenario.team.verdicts[web] = ["invalid"]
    scenario.team.blocked_reruns[web] = asyncio.Event()  # never set
    scenario.team.failing["validator", "Average mobile order value."] = AgentError("max_iterations")

    with pytest.raises(StepFailedError, match="step 't5' failed"):
        scenario.run(COMPARISON)

    # t2's own task had returned before its rerun: the rerun must still end cancelled.
    assert scenario.final_statuses() == {
        "t1": "done",
        "t2": "cancelled",
        "t3": "done",
        "t4": "cancelled",
        "t5": "failed",
    }


def test_a_failing_rerun_fails_the_run_and_cancels_its_validator(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path, DelegationLimits(max_runs_per_input=1))
    task = "Count delivered orders in 2025."
    scenario.team.verdicts[task] = ["invalid"]
    scenario.team.failing_reruns.add(task)

    with pytest.raises(StepFailedError, match="step 't2' failed: max_iterations"):
        scenario.run(SIMPLE)

    assert scenario.final_statuses() == {"t1": "done", "t2": "failed", "t3": "cancelled"}


def test_a_run_always_terminates_within_its_limits(tmp_path: Path) -> None:
    limits = DelegationLimits(max_runs_per_input=3, max_validation_rounds=3, max_retries=10)
    scenario = Scenario(tmp_path, limits)
    scenario.team.verdicts["Average web order value."] = ["invalid"] * 100
    scenario.team.verdicts["Average mobile order value."] = ["invalid"] * 100

    with pytest.raises(ResultRejectedError):
        scenario.run(COMPARISON)

    reruns = [d for d in scenario.decisions() if d[2] in {"retry", "rerun_step"}]
    assert len(reruns) <= limits.max_retries
    assert len(scenario.team.inputs("validator")) <= 2 * limits.max_validation_rounds
    assert not {"pending", "running"} & set(scenario.final_statuses().values())


def test_a_validator_checking_two_results_fails_its_step_explicitly(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path)
    # Built without the plan rules, as if they had changed or been bypassed.
    plan = Plan.model_construct(
        steps=tuple(
            SubTask.model_validate(item)
            for item in (
                step("t1", "discovery", "Find the orders table."),
                step("t2", "sql_analyst", "Average web order value.", "t1"),
                step("t3", "sql_analyst", "Average mobile order value.", "t1"),
                step("t4", "validator", "Check both.", "t2", "t3"),
            )
        )
    )

    with pytest.raises(StepFailedError, match="check exactly one sql_analyst step, not 2"):
        scenario.run(plan)

    assert scenario.team.inputs("validator") == []
    assert scenario.decisions() == [("t4", "input_error", "fail", None, None)]


# --- Depth limit ---


def test_delegation_beyond_the_depth_limit_is_refused(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path)
    deep = RunContext().child().child()  # depth 2: its children would be at depth 3
    scenario.context = deep

    with pytest.raises(DelegationDepthError, match="would exceed the limit of 2"):
        scenario.run(SIMPLE, deep)

    assert scenario.team.calls == []
    [error] = scenario.payloads(ErrorPayload)
    assert error.error_type == "DelegationDepthError"


def test_depth_limit_is_configurable(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path, DelegationLimits(max_depth=3))
    deep = RunContext().child().child()
    scenario.context = deep

    scenario.run(SIMPLE, deep)

    assert {context.depth for _, _, context in scenario.team.calls} == {3}


@pytest.mark.parametrize(
    "limits",
    [
        {"max_depth": 0},
        {"max_parallel": 0},
        {"max_runs_per_input": 0},
        {"max_validation_rounds": 0},
        {"max_retries": -1},
    ],
)
def test_invalid_limits_are_refused(limits: dict[str, int]) -> None:
    with pytest.raises(ValueError, match="greater_than_equal"):
        DelegationLimits.model_validate(limits)


# --- Contexts ---


def test_contexts_of_the_same_source_are_merged() -> None:
    amount = Column(name="amount", data_type="DOUBLE")
    channel = Column(name="channel", data_type="VARCHAR")
    definition = BusinessDefinition(
        term="Active customer", definition="Ordered in the period.", document="kpi.md", location="A"
    )
    first = DataContext(
        data_source="ecommerce",
        tables=(Table(name="ecommerce.orders", columns=(amount,)),),
        definitions=(definition,),
    )
    second = DataContext(
        data_source="ecommerce",
        tables=(
            Table(name="ecommerce.orders", columns=(channel, amount)),
            ORDERS.model_copy(update={"name": "ecommerce.customers"}),
        ),
        definitions=(definition,),
    )

    merged = merge_contexts([first, second])

    assert [t.name for t in merged.tables] == ["ecommerce.orders", "ecommerce.customers"]
    assert [c.name for c in merged.tables[0].columns] == ["amount", "channel"]
    assert merged.definitions == (definition,)


# --- No data access ---


def test_the_supervisor_never_imports_a_connector_or_a_driver() -> None:
    package = Path("src/askmydata/agents/supervisor")
    forbidden = ("askmydata.connectors.", "duckdb", "psycopg", "askmydata.sql")
    imported = {
        node.module or ""
        for path in package.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.ImportFrom)
    } | {
        alias.name
        for path in package.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.Import)
        for alias in node.names
    }

    assert not [module for module in imported if module.startswith(forbidden)]
