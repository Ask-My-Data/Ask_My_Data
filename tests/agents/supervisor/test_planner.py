import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from askmydata.agents import AgentError, RunContext
from askmydata.agents.supervisor import Plan, Planner
from askmydata.agents.supervisor.planning.planner import parse_plan, planner_prompt
from askmydata.harness.models import (
    AssistantMessage,
    ErrorPayload,
    Event,
    PlanPayload,
    SessionStartedPayload,
    SystemMessage,
    TokenUsage,
    ToolCall,
    UserMessage,
)
from askmydata.harness.trace import EventLog
from askmydata.llm import LLMResponse
from askmydata.llm.mock import MockAdapter

QUESTION = "How many orders were delivered in 2025?"
COMPARISON = "Compare the average order value of web and mobile orders in 2025."


def step(step_id: str, agent: str, task: str, *depends_on: str) -> dict[str, Any]:
    reason = f"Needed for {task.lower()}"
    return {"id": step_id, "agent": agent, "task": task, "reason": reason, "depends_on": depends_on}


SIMPLE_PLAN = {
    "steps": [
        step("t1", "discovery", "Find the orders table and its status and date columns."),
        step("t2", "sql_analyst", "Count delivered orders placed in 2025.", "t1"),
        step("t3", "validator", "Check the count of delivered orders.", "t2"),
    ]
}

COMPARISON_PLAN = {
    "steps": [
        step("t1", "discovery", "Find the orders table, its amount and channel columns."),
        step("t2", "sql_analyst", "Average order value of web orders in 2025.", "t1"),
        step("t3", "sql_analyst", "Average order value of mobile orders in 2025.", "t1"),
        step("t4", "validator", "Check the web average.", "t2"),
        step("t5", "validator", "Check the mobile average.", "t3"),
    ]
}

UNCHECKED_PLAN = {"steps": SIMPLE_PLAN["steps"][:2]}  # no validator step


def answer(content: str | dict[str, Any]) -> AssistantMessage:
    return AssistantMessage(content=content if isinstance(content, str) else json.dumps(content))


class Scenario:
    """A planner with a scripted model and a trace in a temporary directory."""

    def __init__(self, tmp_path: Path, *replies: AssistantMessage) -> None:
        usage = TokenUsage(input_tokens=100, output_tokens=50)
        self.model = MockAdapter(
            [LLMResponse(message=r, usage=usage, model="mock") for r in replies]
        )
        self.trace = EventLog(tmp_path / "traces", {})
        self.planner = Planner(self.model, self.trace)
        self.context = RunContext().child()

    def plan(self, question: str = QUESTION) -> Plan:
        return asyncio.run(self.planner.plan(question, self.context))

    def events(self) -> list[Event]:
        [path] = self.trace.directory.iterdir()  # one planning session per test
        return self.trace.load(path.stem)


def test_simple_question_gives_one_step_per_agent(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path, answer(SIMPLE_PLAN))

    plan = scenario.plan()

    assert [(s.id, s.agent, s.depends_on) for s in plan.steps] == [
        ("t1", "discovery", ()),
        ("t2", "sql_analyst", ("t1",)),
        ("t3", "validator", ("t2",)),
    ]


def test_multi_step_question_gives_independent_branches(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path, answer(COMPARISON_PLAN))

    plan = scenario.plan(COMPARISON)

    analyses = [s for s in plan.steps if s.agent == "sql_analyst"]
    assert [(s.id, s.depends_on) for s in analyses] == [("t2", ("t1",)), ("t3", ("t1",))]
    checks = [s for s in plan.steps if s.agent == "validator"]
    assert [s.depends_on for s in checks] == [("t2",), ("t3",)]


def test_model_gets_the_prompt_from_the_code_and_the_question_without_tools(
    tmp_path: Path,
) -> None:
    scenario = Scenario(tmp_path, answer(SIMPLE_PLAN))

    scenario.plan()

    [(messages, tools)] = scenario.model.calls
    assert messages == [SystemMessage(content=planner_prompt()), UserMessage(content=QUESTION)]
    assert tools == []


def test_plan_is_recorded_in_the_trace(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path, answer(SIMPLE_PLAN))

    plan = scenario.plan()

    events = scenario.events()
    assert [event.type for event in events] == [
        "session_started",
        "llm_call",
        "session_ended",
        "plan",
    ]
    assert {event.actor for event in events} == {"supervisor"}
    started = events[0].payload
    assert isinstance(started, SessionStartedPayload)
    assert started.system_prompt == planner_prompt()
    # The planning run is linked to the session that asked for it.
    assert {event.session_id for event in events} == {scenario.context.session_id}
    assert started.parent_session_id == scenario.context.parent_session_id
    assert events[-1].payload == plan.to_payload()


def test_plan_in_a_markdown_code_fence_is_accepted(tmp_path: Path) -> None:
    fenced = answer(f"```json\n{json.dumps(SIMPLE_PLAN, indent=2)}\n```")

    assert Scenario(tmp_path, fenced).plan() == Plan.model_validate(SIMPLE_PLAN)


def test_invalid_plan_gets_one_correction(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path, answer(UNCHECKED_PLAN), answer(SIMPLE_PLAN))

    plan = scenario.plan()

    assert plan == Plan.model_validate(SIMPLE_PLAN)
    # The model receives its rejected plan and the errors to fix.
    correction = scenario.model.calls[1][0][-1]
    assert isinstance(correction, UserMessage)
    assert "sql_analyst step 't2' is not checked by a validator step" in correction.content
    events = scenario.events()
    assert [event.type for event in events] == [
        *["session_started", "llm_call", "session_ended", "error"],
        *["session_started", "llm_call", "session_ended", "plan"],
    ]
    rejected = events[3].payload
    assert isinstance(rejected, ErrorPayload)
    assert rejected.error_type == "InvalidPlanError"
    assert "is not checked by a validator step" in rejected.message


def test_planning_fails_explicitly_when_the_correction_is_invalid(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path, answer(UNCHECKED_PLAN), answer("I cannot plan this."))

    with pytest.raises(AgentError, match="no valid plan after correction: Invalid JSON"):
        scenario.plan()

    events = scenario.events()
    assert [event.type for event in events].count("error") == 2
    assert not any(isinstance(event.payload, PlanPayload) for event in events)
    assert len(scenario.model.calls) == 2  # bounded: no third attempt


def test_a_model_failure_becomes_an_agent_error(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path)  # no scripted reply: the model call fails

    with pytest.raises(AgentError, match="the planning model call failed"):
        scenario.plan()


def test_a_tool_call_instead_of_a_plan_stops_planning(tmp_path: Path) -> None:
    call = ToolCall(id="c1", name="run_sql", arguments={"sql": "SELECT 1"})
    scenario = Scenario(tmp_path, AssistantMessage(tool_calls=(call,)))

    with pytest.raises(AgentError, match="call_budget_exhausted"):
        scenario.plan()


def test_planner_handles_several_questions_at_once(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path, answer(SIMPLE_PLAN), answer(COMPARISON_PLAN))

    async def plan_both() -> tuple[Plan, Plan]:
        return await asyncio.gather(
            scenario.planner.plan(QUESTION, RunContext().child()),
            scenario.planner.plan(COMPARISON, RunContext().child()),
        )

    plans = asyncio.run(plan_both())

    assert sorted(len(plan.steps) for plan in plans) == [3, 5]
    assert len(list(scenario.trace.directory.iterdir())) == 2  # one session each


@pytest.mark.parametrize(
    ("content", "error"),
    [
        (" ", "Invalid JSON"),
        ("Here is the plan: {}", "Invalid JSON"),
        ('{"steps": []}', "steps: Tuple should have at least 1 item"),
        ('{"plan": []}', "steps: Field required"),
    ],
)
def test_parse_plan_describes_what_is_wrong(content: str, error: str) -> None:
    with pytest.raises(ValueError, match=error):
        parse_plan(AssistantMessage(content=content))
