"""Fault plans written in a flag or a configuration (#25)."""

import pytest

from askmydata.faults import ENV_VAR, Fault, FaultInjector, FaultPlan


def test_a_flag_lists_faults_with_an_optional_target_and_count() -> None:
    plan = FaultPlan.parse("llm_timeout, tool_unavailable@ecommerce:1,agent_failure@sql_analyst:2")

    assert plan.faults == (
        Fault(kind="llm_timeout"),
        Fault(kind="tool_unavailable", target="ecommerce", times=1),
        Fault(kind="agent_failure", target="sql_analyst", times=2),
    )


def test_a_count_without_a_target_applies_to_every_target() -> None:
    assert FaultPlan.parse("sql_error:3").faults == (Fault(kind="sql_error", times=3),)


@pytest.mark.parametrize("spec", ["", " ", ",", " , "])
def test_an_empty_flag_injects_nothing(spec: str) -> None:
    plan = FaultPlan.parse(spec)

    assert plan.faults == ()
    assert not FaultInjector(plan).enabled


@pytest.mark.parametrize(
    ("spec", "reason"),
    [
        ("disk_full", "Unknown fault kind"),
        ("llm_timeout@", "Missing target"),
        ("sql_error:two", "positive integer"),
        ("sql_error:-1", "positive integer"),
        ("sql_error:0", "Invalid fault"),
    ],
)
def test_a_malformed_flag_is_refused_with_a_clear_message(spec: str, reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        FaultPlan.parse(spec)


def test_the_plan_is_read_from_the_environment() -> None:
    plan = FaultPlan.from_env({ENV_VAR: "agent_failure@validator"})

    assert plan.faults == (Fault(kind="agent_failure", target="validator"),)
    assert FaultPlan.from_env({}).faults == ()


def test_a_configuration_gives_the_same_plan_as_the_flag() -> None:
    config = {"faults": [{"kind": "tool_unavailable", "target": "ecommerce", "times": 1}]}

    assert FaultPlan.model_validate(config) == FaultPlan.parse("tool_unavailable@ecommerce:1")
