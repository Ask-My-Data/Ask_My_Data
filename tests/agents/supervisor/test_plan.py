from typing import Any

import pytest
from pydantic import ValidationError

from askmydata.agents.supervisor import MAX_STEPS, Plan
from askmydata.harness.models import PlannedStep, PlanPayload


def step(step_id: str, agent: str, *depends_on: str) -> dict[str, Any]:
    return {
        "id": step_id,
        "agent": agent,
        "task": f"Task {step_id}.",
        "reason": f"Reason {step_id}.",
        "depends_on": list(depends_on),
    }


SIMPLE = [step("t1", "discovery"), step("t2", "sql_analyst", "t1"), step("t3", "validator", "t2")]

COMPARISON = [
    step("t1", "discovery"),
    step("t2", "sql_analyst", "t1"),
    step("t3", "sql_analyst", "t1"),
    step("t4", "validator", "t2"),
    step("t5", "validator", "t3"),
]


def plan(*steps: dict[str, Any]) -> Plan:
    return Plan.model_validate({"steps": list(steps)})


def refused(*steps: dict[str, Any]) -> str:
    with pytest.raises(ValidationError) as error:
        plan(*steps)
    return str(error.value)


@pytest.mark.parametrize(
    "steps",
    [
        SIMPLE,
        COMPARISON,
        [step("t1", "discovery")],  # a definition question needs no SQL
        [step("t1", "discovery"), step("t2", "discovery")],
        # A step can use two discovery steps, and a validator can also read a discovery step.
        [
            step("a", "discovery"),
            step("b", "discovery"),
            step("c", "sql_analyst", "a", "b"),
            step("d", "validator", "a", "c"),
        ],
    ],
)
def test_valid_plans(steps: list[dict[str, Any]]) -> None:
    assert [s.id for s in plan(*steps).steps] == [s["id"] for s in steps]


@pytest.mark.parametrize(
    ("steps", "error"),
    [
        ([step("t1", "planner")], "Input should be 'discovery', 'sql_analyst' or 'validator'"),
        ([step("t1", "discovery"), step("t1", "discovery")], "step 't1' is defined twice"),
        ([step("t1", "discovery", "t2"), step("t2", "discovery")], "'t2', which is not before it"),
        ([step("t1", "discovery", "t1")], "'t1', which is not before it"),  # no self-dependency
        ([step("t1", "discovery"), step("t2", "discovery", "t1", "t1")], "dependency twice"),
        (
            [step("t1", "sql_analyst"), step("t2", "validator", "t1")],
            "sql_analyst step 't1' must depend on a discovery step",
        ),
        (
            [step("t1", "discovery"), step("t2", "sql_analyst", "t1")],
            "sql_analyst step 't2' is not checked by a validator step",
        ),
        (
            [step("t1", "discovery"), step("t2", "validator", "t1")],
            "validator step 't2' must depend on exactly one sql_analyst step",
        ),
        (
            [
                step("t1", "discovery"),
                step("t2", "sql_analyst", "t1"),
                step("t3", "sql_analyst", "t1"),
                step("t4", "validator", "t2", "t3"),  # one check per result
            ],
            "validator step 't4' must depend on exactly one sql_analyst step",
        ),
        (
            [
                step("t1", "discovery"),
                step("t2", "sql_analyst", "t1"),
                step("t3", "validator", "t2"),
                step("t4", "validator", "t2"),  # one validator per result
            ],
            "sql_analyst step 't2' is checked by several validator steps",
        ),
        ([], "at least 1 item"),
        ([step("T 1", "discovery")], "String should match pattern"),
    ],
)
def test_invalid_plans(steps: list[dict[str, Any]], error: str) -> None:
    assert error in refused(*steps)


def test_every_broken_rule_is_reported_at_once() -> None:
    message = refused(step("t1", "sql_analyst"), step("t1", "discovery", "t9"))

    assert "must depend on a discovery step" in message
    assert "is not checked by a validator step" in message
    assert "defined twice" in message
    assert "'t9', which is not before it" in message


def test_plan_size_is_bounded() -> None:
    steps = [step(f"t{n}", "discovery") for n in range(MAX_STEPS + 1)]

    assert f"at most {MAX_STEPS} items" in refused(*steps)
    plan(*steps[:MAX_STEPS])


def test_unknown_fields_are_refused() -> None:
    assert "Extra inputs are not permitted" in refused({**SIMPLE[0], "sql": "SELECT 1"})


def test_plan_converts_to_its_trace_event() -> None:
    payload = plan(*SIMPLE).to_payload()

    assert payload == PlanPayload(
        steps=(
            PlannedStep(id="t1", agent="discovery", task="Task t1.", reason="Reason t1."),
            PlannedStep(
                id="t2",
                agent="sql_analyst",
                task="Task t2.",
                reason="Reason t2.",
                depends_on=("t1",),
            ),
            PlannedStep(
                id="t3", agent="validator", task="Task t3.", reason="Reason t3.", depends_on=("t2",)
            ),
        )
    )
