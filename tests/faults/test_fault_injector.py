"""The injector fires the same way for the same plan and calls (#25)."""

from askmydata.faults import FaultInjector, FaultKind, FaultPlan


def fired(spec: str, calls: list[tuple[FaultKind, str]]) -> list[bool]:
    injector = FaultInjector(FaultPlan.parse(spec))
    return [injector.fires(kind, target) for kind, target in calls]


def test_a_fault_without_count_fires_on_every_matching_call() -> None:
    assert fired("llm_timeout", [("llm_timeout", "llm")] * 4) == [True] * 4


def test_a_fault_with_a_count_fires_on_the_first_calls_only() -> None:
    assert fired("sql_error:2", [("sql_error", "shop")] * 4) == [True, True, False, False]


def test_a_fault_fires_only_for_its_kind_and_target() -> None:
    calls: list[tuple[FaultKind, str]] = [
        ("agent_failure", "discovery"),
        ("agent_failure", "sql_analyst"),
        ("sql_error", "sql_analyst"),
    ]

    assert fired("agent_failure@sql_analyst", calls) == [False, True, False]


def test_each_fault_keeps_its_own_count() -> None:
    calls: list[tuple[FaultKind, str]] = [
        ("sql_error", "a"),
        ("sql_error", "a"),
        ("sql_error", "b"),
        ("sql_error", "b"),
    ]

    assert fired("sql_error@a:1,sql_error@b:1", calls) == [True, False, True, False]


def test_the_same_plan_and_calls_give_the_same_failures() -> None:
    calls: list[tuple[FaultKind, str]] = [("tool_unavailable", "shop"), ("sql_error", "shop")] * 3
    spec = "tool_unavailable:2,sql_error@shop:1"

    assert fired(spec, calls) == fired(spec, calls)


def test_the_injector_counts_the_calls_it_made_fail() -> None:
    injector = FaultInjector(FaultPlan.parse("sql_error:2"))
    for _ in range(5):
        injector.fires("sql_error", "shop")

    assert injector.enabled
    assert injector.injected == 2
    assert not FaultInjector().enabled
