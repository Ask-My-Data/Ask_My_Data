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
    StepFailedError,
    StepOutput,
)
from askmydata.agents.supervisor.delegation import merge_contexts
from askmydata.connectors import Capabilities, Column, QueryResult, Table
from askmydata.harness.models import (
    DelegationEndedPayload,
    DelegationStartedPayload,
    ErrorPayload,
    Event,
)
from askmydata.harness.trace import EventLog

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
        return SQLAnalystOutput(query=query, analysis=f"Result of {request.task}")

    async def _validate(self, request: ValidatorInput) -> ValidatorOutput:
        return ValidatorOutput(verdict="valid", reasons=(f"{request.task} is correct.",))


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


# --- Running a plan ---


def test_every_step_is_run_by_its_agent(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path)

    outputs = scenario.run(SIMPLE)

    assert [name for name, _, _ in scenario.team.calls] == ["discovery", "sql_analyst", "validator"]
    assert list(outputs) == ["t1", "t2", "t3"]
    assert isinstance(outputs["t1"], DiscoveryOutput)
    assert isinstance(outputs["t2"], SQLAnalystOutput)
    assert outputs["t3"] == ValidatorOutput(
        verdict="valid", reasons=("Count delivered orders in 2025. is correct.",)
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

    events = scenario.events()
    assert [event.type for event in events] == ["delegation_started", "delegation_ended"] * 3
    assert {event.actor for event in events} == {"supervisor"}
    started = scenario.payloads(DelegationStartedPayload)
    assert [(s.step_id, s.agent, s.reason, s.depth) for s in started] == [
        ("t1", "discovery", "Reason for t1.", 1),
        ("t2", "sql_analyst", "Reason for t2.", 1),
        ("t3", "validator", "Reason for t3.", 1),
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


def test_an_unexpected_error_is_recorded_and_raised(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path)
    scenario.team.failing["discovery", "Find the orders table."] = RuntimeError("bug")

    with pytest.raises(RuntimeError, match="bug"):
        scenario.run(SIMPLE)

    [ended] = scenario.payloads(DelegationEndedPayload)
    assert (ended.status, ended.error_type) == ("failed", "RuntimeError")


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


@pytest.mark.parametrize("limits", [{"max_depth": 0}, {"max_parallel": 0}])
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
