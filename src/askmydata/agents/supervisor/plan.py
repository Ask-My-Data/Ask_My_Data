"""The supervisor's plan: ordered sub-tasks, each given to one specialized agent.

The model writes the plan; code checks it before anything runs (`plan_errors`). The rules and
their reasons are in `docs/supervisor.md`.
"""

from __future__ import annotations

from typing import Literal, Self

from pydantic import Field, model_validator

from askmydata.harness.models import NonEmptyStr, PlannedStep, PlanPayload, Record

AgentName = Literal["discovery", "sql_analyst", "validator"]

MAX_STEPS = 8
"""Most sub-tasks in one plan, so a run stays bounded however the model splits the question."""

STEP_ID = r"^[a-z][a-z0-9_]{0,15}$"


class SubTask(Record):
    """One step of the plan. `depends_on` lists earlier steps whose outputs this one needs."""

    id: str = Field(pattern=STEP_ID)
    agent: AgentName
    task: NonEmptyStr = Field(min_length=1, max_length=1000)
    reason: NonEmptyStr = Field(min_length=1, max_length=1000)
    depends_on: tuple[str, ...] = ()


class Plan(Record):
    """A checked plan: steps are in an order where every dependency comes first."""

    steps: tuple[SubTask, ...] = Field(min_length=1, max_length=MAX_STEPS)

    @model_validator(mode="after")
    def _follows_the_rules(self) -> Self:
        errors = plan_errors(self.steps)
        if errors:
            raise ValueError("; ".join(errors))
        return self

    def to_payload(self) -> PlanPayload:
        """The trace event of this plan (the harness does not know the agent names)."""
        return PlanPayload(
            steps=tuple(
                PlannedStep(
                    id=step.id,
                    agent=step.agent,
                    task=step.task,
                    reason=step.reason,
                    depends_on=step.depends_on,
                )
                for step in self.steps
            )
        )


def plan_errors(steps: tuple[SubTask, ...]) -> list[str]:
    """Every broken rule, so the model can fix them all in one correction."""
    errors: list[str] = []
    seen: dict[str, SubTask] = {}
    checks: dict[str, int] = {}  # sql_analyst step -> validator steps checking it

    for step in steps:
        if step.id in seen:
            errors.append(f"step {step.id!r} is defined twice")
        for dependency in step.depends_on:
            if dependency not in seen:
                errors.append(f"step {step.id!r} depends on {dependency!r}, which is not before it")
        if len(set(step.depends_on)) != len(step.depends_on):
            errors.append(f"step {step.id!r} lists a dependency twice")

        inputs = {seen[d].agent for d in step.depends_on if d in seen}
        if step.agent == "sql_analyst" and "discovery" not in inputs:
            errors.append(f"sql_analyst step {step.id!r} must depend on a discovery step")
        if step.agent == "validator":
            checked = [d for d in step.depends_on if d in seen and seen[d].agent == "sql_analyst"]
            if len(checked) != 1:
                errors.append(
                    f"validator step {step.id!r} must depend on exactly one sql_analyst step"
                )
            for checked_id in checked:
                checks[checked_id] = checks.get(checked_id, 0) + 1
        seen.setdefault(step.id, step)

    for step in steps:
        if step.agent != "sql_analyst":
            continue
        if step.id not in checks:
            errors.append(f"sql_analyst step {step.id!r} is not checked by a validator step")
        elif checks[step.id] > 1:
            # A rejected result is rerun by its validator step (#14): with two of them, one
            # verdict could be about a result the other one replaced.
            errors.append(f"sql_analyst step {step.id!r} is checked by several validator steps")
    return errors
