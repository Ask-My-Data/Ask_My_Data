"""Acceptance test F02: a complex question is delegated to at least 2 specialized agents and every
supervisor decision is visible in the trace (#16).

Everything is real except the model and the specialized agents: the supervisor (planner,
delegator, synthesizer) and the event log on disk. The model is the scripted mock adapter and the
network is blocked (`offline` fixture), so the test is deterministic and runs offline. The agents
are stubs with fixed outputs behind the `Agent` interface (the real ones are F03), so F02 is
tested on its own.

The question needs two SQL results. The first answer to the customer count forgets the status
filter: the validator rejects it, and the supervisor reruns the step with the reasons as feedback.
"""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from askmydata.agents import RunContext
from askmydata.agents.contracts import (
    DataContext,
    DiscoveryInput,
    DiscoveryOutput,
    ExecutedQuery,
    SQLAnalystInput,
    SQLAnalystOutput,
    ValidatorInput,
    ValidatorOutput,
)
from askmydata.agents.supervisor import AgentTeam, Answer, Supervisor
from askmydata.connectors import Capabilities, Column, QueryResult, Table
from askmydata.harness.models import (
    AnswerPayload,
    ArbitrationPayload,
    AssistantMessage,
    DelegationStartedPayload,
    Event,
    PlanPayload,
    SessionStartedPayload,
    StepStatusPayload,
    TokenUsage,
)
from askmydata.harness.trace import EventLog
from askmydata.llm import LLMResponse
from askmydata.llm.mock import MockAdapter

pytestmark = pytest.mark.usefixtures("offline")

QUESTION = (
    "In 2025, which product category brought the most revenue from delivered orders, "
    "and how many customers placed those orders?"
)
REVENUE = "Revenue of delivered orders in 2025 by product category."
CUSTOMERS = "Number of distinct customers with a delivered order in 2025."
TABLES = tuple(
    Table(name=f"ecommerce.{name}", columns=(Column(name=column, data_type="INTEGER"),))
    for name, column in [
        ("orders", "order_id"),
        ("order_items", "quantity"),
        ("products", "product_id"),
    ]
)


def step(step_id: str, agent: str, task: str, reason: str, *depends_on: str) -> dict[str, Any]:
    return {"id": step_id, "agent": agent, "task": task, "reason": reason, "depends_on": depends_on}


PLAN = {
    "steps": [
        step("t1", "discovery", "Find the order, item and product tables.", "SQL needs a schema."),
        step("t2", "sql_analyst", REVENUE, "Gives the top category.", "t1"),
        step("t3", "sql_analyst", CUSTOMERS, "Gives the customer count.", "t1"),
        step("t4", "validator", "Check the revenue by category.", "Revenue must be checked.", "t2"),
        step("t5", "validator", "Check the customer count.", "The count must be checked.", "t3"),
    ]
}
TEXT = "Electronics brought the most revenue in 2025 (48210.5); 812 customers placed those orders."
REJECTION = "The orders are not filtered on status = 'delivered'."

IN_2025 = "year(o.order_date) = 2025"
QUERIES = {
    REVENUE: (
        "SELECT p.category, sum(i.quantity * i.unit_price) AS revenue FROM ecommerce.orders o "
        "JOIN ecommerce.order_items i USING (order_id) JOIN ecommerce.products p USING "
        f"(product_id) WHERE o.status = 'delivered' AND {IN_2025} GROUP BY p.category "
        "ORDER BY revenue DESC LIMIT 1",
        48210.5,
    ),
    CUSTOMERS: (
        "SELECT count(DISTINCT o.customer_id) FROM ecommerce.orders o "
        f"WHERE o.status = 'delivered' AND {IN_2025}",
        812,
    ),
}
UNFILTERED = f"SELECT count(DISTINCT o.customer_id) FROM ecommerce.orders o WHERE {IN_2025}"


class Discovery:
    name = "discovery"

    async def run(self, request: DiscoveryInput, context: RunContext) -> DiscoveryOutput:
        return DiscoveryOutput(context=DataContext(data_source="ecommerce", tables=TABLES))


class Analyst:
    """Forgets the status filter on the customer count until the validator says so."""

    name = "sql_analyst"

    async def run(self, request: SQLAnalystInput, context: RunContext) -> SQLAnalystOutput:
        sql, value = QUERIES[request.task]
        if request.task == CUSTOMERS and not request.feedback:
            sql, value = UNFILTERED, 1290
        query = ExecutedQuery(sql=sql, result=QueryResult(columns=("value",), rows=((value,),)))
        return SQLAnalystOutput(query=query, analysis=f"The result is {value}.")


class Validator:
    name = "validator"

    async def run(self, request: ValidatorInput, context: RunContext) -> ValidatorOutput:
        if "delivered" not in request.query.sql:
            return ValidatorOutput(verdict="invalid", reasons=(REJECTION,))
        return ValidatorOutput(verdict="valid", reasons=("Correct filters and period.",))


def reply(content: dict[str, Any]) -> LLMResponse:
    message = AssistantMessage(content=json.dumps(content))
    return LLMResponse(message=message, usage=TokenUsage(), model="mock")


def ask(traces: Path) -> tuple[Answer, str, MockAdapter]:
    """Answer the question with a new supervisor; return the answer, the user's session and the
    scripted model."""
    model = MockAdapter([reply(PLAN), reply({"answer": TEXT})])
    capabilities = Capabilities(dialect="duckdb", supports_joins=True, max_rows=1000)
    team = AgentTeam(Discovery(), Analyst(), Validator())
    supervisor = Supervisor(model, team, lambda _: capabilities, EventLog(traces, {}))
    context = RunContext()
    answer = asyncio.run(supervisor.answer(QUESTION, "ecommerce", context))
    return answer, context.session_id, model


def run_trace(traces: Path, root: str) -> dict[str, list[Event]]:
    """Every session of the run started in `root`, read back from disk by a new event log.

    Sessions are linked by `session_started.parent_session_id` (planning, synthesis) and by
    `delegation_started.child_session_id` (the agents).
    """
    log = EventLog(traces, {})
    sessions = {path.stem: log.load(path.stem) for path in traces.glob("*.jsonl")}
    parents: dict[str, str] = {}
    for session_id, events in sessions.items():
        for event in events:
            match event.payload:
                case SessionStartedPayload(parent_session_id=str(parent)):
                    parents[session_id] = parent
                case DelegationStartedPayload(child_session_id=child):
                    parents[child] = session_id

    def in_run(session_id: str) -> bool:
        while session_id != root:
            if session_id not in parents:
                return False
            session_id = parents[session_id]
        return True

    return {sid: events for sid, events in sessions.items() if in_run(sid)}


def payloads[T](events: list[Event], kind: type[T]) -> list[T]:
    return [event.payload for event in events if isinstance(event.payload, kind)]


def test_a_complex_question_is_delegated_to_at_least_two_specialized_agents(
    tmp_path: Path,
) -> None:
    answer, root, _ = ask(tmp_path)

    delegations = payloads(run_trace(tmp_path, root)[root], DelegationStartedPayload)
    agents = {delegation.agent for delegation in delegations}
    assert len(agents) >= 2
    assert agents == {"discovery", "sql_analyst", "validator"}
    # Each run of an agent has its own child session, one level below the user's.
    assert len({d.child_session_id for d in delegations}) == len(delegations)
    assert {d.depth for d in delegations} == {1}
    assert answer.text == TEXT
    assert answer.verification == "verified"
    assert [result.query.result.rows for result in answer.results] == [((48210.5,),), ((812,),)]


def test_every_supervisor_decision_is_visible_in_the_trace(tmp_path: Path) -> None:
    _, root, _ = ask(tmp_path)

    run = run_trace(tmp_path, root)
    user_session = run[root]
    # 1. The plan, with the reason of each step, in the planning session under the user's.
    [plan] = [
        p for sid, events in run.items() if sid != root for p in payloads(events, PlanPayload)
    ]
    assert [(s.id, s.agent, s.reason) for s in plan.steps] == [
        (s["id"], s["agent"], s["reason"]) for s in PLAN["steps"]
    ]
    # 2. Each delegation, with the agent chosen and the reason from the plan.
    reasons = {s["id"]: s["reason"] for s in PLAN["steps"]}
    delegations = payloads(user_session, DelegationStartedPayload)
    assert {(d.step_id, d.reason) for d in delegations} == set(reasons.items())
    # 3. The rejection and the decision to rerun the checked step with the validator's reasons.
    [arbitration] = payloads(user_session, ArbitrationPayload)
    assert (arbitration.step_id, arbitration.cause, arbitration.decision) == (
        "t5",
        "rejected_by_validator",
        "rerun_step",
    )
    assert (arbitration.target_step_id, arbitration.reasons) == ("t3", (REJECTION,))
    reruns = [(d.attempt, d.input["feedback"]) for d in delegations if d.step_id == "t3"]
    assert reruns == [(1, []), (2, [REJECTION])]
    # 4. Every step ends done, and the answer closes the user's session.
    last_status = {s.step_id: s.status for s in payloads(user_session, StepStatusPayload)}
    assert last_status == dict.fromkeys(reasons, "done")
    answer = user_session[-1].payload
    assert isinstance(answer, AnswerPayload)
    assert answer.verification == "verified"
    assert {event.actor for event in user_session} == {"supervisor"}


def test_the_run_is_deterministic(tmp_path: Path) -> None:
    first, first_root, first_model = ask(tmp_path / "first")
    second, second_root, second_model = ask(tmp_path / "second")

    def decisions(traces: Path, root: str) -> list[tuple[str, ...]]:
        """The user's session without timestamps, durations or session IDs."""
        return [
            (event.type, *(str(getattr(event.payload, f, "")) for f in ("step_id", "status")))
            for event in run_trace(traces, root)[root]
        ]

    assert first.model_dump(mode="json") == second.model_dump(mode="json")
    assert decisions(tmp_path / "first", first_root) == decisions(tmp_path / "second", second_root)
    assert first_model.calls == second_model.calls
    assert len(first_model.calls) == 2  # planning, then synthesis
