"""How the input of each agent is built from the outputs of the steps it depends on.

The model chose the agents in the plan, but code builds their inputs: outputs are passed between
agents by code, never written by the model.
"""

from collections.abc import Mapping, Sequence

from askmydata.agents.contracts import (
    DataContext,
    DiscoveryOutput,
    SQLAnalystInput,
    SQLAnalystOutput,
    ValidatorInput,
)
from askmydata.agents.supervisor.delegation.models import CapabilitiesLookup, StepOutput
from askmydata.agents.supervisor.planning.plan import SubTask
from askmydata.connectors import Table
from askmydata.errors import AskMyDataError


class StepInputError(AskMyDataError):
    """The input of a step cannot be built from the outputs of its dependencies."""

    code = "step_input"
    user_message = "A step of the plan could not be prepared from the previous results."


def sql_analyst_input(
    step: SubTask,
    outputs: Mapping[str, StepOutput],
    data_source: str,
    capabilities_for: CapabilitiesLookup,
) -> SQLAnalystInput:
    """The step's task, with the context found by its discovery dependencies.

    SQL only runs on `data_source`, the source the user asked about: discovery chooses where to
    look, so code checks it rather than trusting it.
    """
    found = [output.context for output in outputs.values() if isinstance(output, DiscoveryOutput)]
    context = merge_contexts(found)
    if context.data_source != data_source:
        raise StepInputError(
            f"its discovery steps found the data source {context.data_source!r}, "
            f"but the question is about {data_source!r}"
        )
    try:
        capabilities = capabilities_for(context.data_source)
    except LookupError:
        raise StepInputError(f"unknown data source {context.data_source!r}") from None
    return SQLAnalystInput(task=step.task, context=context, capabilities=capabilities)


def checked_step(outputs: Mapping[str, StepOutput]) -> tuple[str, SQLAnalystOutput]:
    """The `sql_analyst` dependency of a validator step, and its output.

    The plan rules guarantee there is exactly one; a plan that breaks them raises
    `StepInputError`, so the step fails explicitly (no retry) instead of crashing.
    """
    checked = [
        (step_id, output)
        for step_id, output in outputs.items()
        if isinstance(output, SQLAnalystOutput)
    ]
    if len(checked) != 1:
        raise StepInputError(f"it must check exactly one sql_analyst step, not {len(checked)}")
    return checked[0]


def validator_input(
    question: str, analyst_input: SQLAnalystInput, analysis: SQLAnalystOutput
) -> ValidatorInput:
    """The user's question, and the task, context and result of the checked step."""
    return ValidatorInput(
        question=question,
        task=analyst_input.task,
        context=analyst_input.context,
        query=analysis.query,
        analysis=analysis.analysis,
    )


def merge_contexts(contexts: Sequence[DataContext]) -> DataContext:
    """One context from several discovery steps, which must have found the same data source."""
    sources = sorted({context.data_source for context in contexts})
    if len(sources) != 1:
        raise StepInputError(f"its discovery steps found different data sources: {sources}")
    tables: dict[str, Table] = {}
    for context in contexts:
        for table in context.tables:
            tables[table.name] = _merge_tables(tables.get(table.name), table)
    definitions = tuple(dict.fromkeys(d for context in contexts for d in context.definitions))
    return DataContext(
        data_source=sources[0], tables=tuple(tables.values()), definitions=definitions
    )


def _merge_tables(known: Table | None, table: Table) -> Table:
    """The relevant columns found by every discovery step, in the order they were found."""
    if known is None:
        return table
    names = {column.name for column in known.columns}
    return known.model_copy(
        update={
            "columns": known.columns + tuple(c for c in table.columns if c.name not in names),
            "primary_key": known.primary_key or table.primary_key,
            "foreign_keys": tuple(dict.fromkeys(known.foreign_keys + table.foreign_keys)),
        }
    )
