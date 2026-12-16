"""The facts of an answer, taken by code from the outputs of a plan run: results and sources."""

from collections.abc import Mapping

from askmydata.agents.base import AgentError
from askmydata.agents.contracts import (
    DataContext,
    DiscoveryOutput,
    SQLAnalystOutput,
    ValidatorOutput,
)
from askmydata.agents.supervisor.delegation import StepOutput, merge_contexts
from askmydata.agents.supervisor.planning.plan import Plan, SubTask
from askmydata.agents.supervisor.synthesis.answer import AnswerResult, AnswerSources
from askmydata.connectors import Table


class SynthesisError(AgentError):
    """The outputs of the plan cannot be turned into an answer."""

    code = "synthesis_failed"
    retryable = False
    user_message = "The results could not be turned into an answer."


def collect_results(plan: Plan, outputs: Mapping[str, StepOutput]) -> tuple[AnswerResult, ...]:
    """One result per `sql_analyst` step, in plan order, with the verdict of its validator.

    The plan rules give each `sql_analyst` step exactly one validator step. A rejected result
    never reaches this point (the run fails first, #14); it is refused again here so that no
    other path can return it.
    """
    verdicts = _verdicts(plan, outputs)
    results = []
    for step in plan.steps:
        if step.agent != "sql_analyst":
            continue
        analysis = _output(outputs, step.id, SQLAnalystOutput)
        check = verdicts.get(step.id)
        if check is None:
            raise SynthesisError(f"the result of step {step.id!r} was not checked by a validator")
        if check.verdict == "invalid":
            raise SynthesisError(f"the result of step {step.id!r} was rejected by the validator")
        results.append(
            AnswerResult(
                step_id=step.id,
                task=step.task,
                query=analysis.query,
                analysis=analysis.analysis,
                verdict=check.verdict,
                reasons=check.reasons,
            )
        )
    return tuple(results)


def collect_sources(
    plan: Plan, outputs: Mapping[str, StepOutput], data_source: str
) -> AnswerSources:
    """The tables and definitions behind the answer, in the order they were found.

    When SQL ran, they come from the contexts given to the SQL steps (the same merge as in
    delegation). Otherwise they come from every discovery step that searched `data_source`.
    """
    sql_steps = [step for step in plan.steps if step.agent == "sql_analyst"]
    if sql_steps:
        contexts = [_sql_context(step, outputs) for step in sql_steps]
    else:
        contexts = _discovery_contexts(outputs, data_source)
    tables = dict.fromkeys(table.name for context in contexts for table in context.tables)
    definitions = dict.fromkeys(d for context in contexts for d in context.definitions)
    return AnswerSources(
        data_source=data_source, tables=tuple(tables), definitions=tuple(definitions)
    )


def discovered_tables(outputs: Mapping[str, StepOutput], data_source: str) -> tuple[Table, ...]:
    """Every table found on `data_source`, once, with the columns of its first discovery."""
    tables: dict[str, Table] = {}
    for context in _discovery_contexts(outputs, data_source):
        for table in context.tables:
            tables.setdefault(table.name, table)
    return tuple(tables.values())


def _discovery_contexts(outputs: Mapping[str, StepOutput], data_source: str) -> list[DataContext]:
    found = (output for output in outputs.values() if isinstance(output, DiscoveryOutput))
    return [output.context for output in found if output.context.data_source == data_source]


def _verdicts(plan: Plan, outputs: Mapping[str, StepOutput]) -> dict[str, ValidatorOutput]:
    """The last verdict on each `sql_analyst` step, by the id of that step.

    The plan rules give each validator exactly one `sql_analyst` dependency; a plan that breaks
    them raises `SynthesisError`, like every other failure of synthesis.
    """
    sql_steps = {step.id for step in plan.steps if step.agent == "sql_analyst"}
    verdicts = {}
    for step in plan.steps:
        if step.agent != "validator":
            continue
        checked = [d for d in step.depends_on if d in sql_steps]
        if len(checked) != 1:
            raise SynthesisError(
                f"validator step {step.id!r} checks {len(checked)} sql_analyst steps, not one"
            )
        verdicts[checked[0]] = _output(outputs, step.id, ValidatorOutput)
    return verdicts


def _sql_context(step: SubTask, outputs: Mapping[str, StepOutput]) -> DataContext:
    found = [outputs[d] for d in step.depends_on]
    return merge_contexts([o.context for o in found if isinstance(o, DiscoveryOutput)])


def _output[T: StepOutput](outputs: Mapping[str, StepOutput], step_id: str, kind: type[T]) -> T:
    output = outputs.get(step_id)
    if not isinstance(output, kind):
        raise SynthesisError(f"step {step_id!r} has no {kind.__name__}")
    return output
