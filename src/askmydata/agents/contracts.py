"""Inputs and outputs of the agents.

Contracts are exchanged between Python components. They are not prompts: each agent chooses
what it shows to its model. The model selects and explains, and code adds the facts (schema,
SQL, rows, definitions). See docs/agent-contracts.md.
"""

from typing import Literal

from pydantic import Field

from askmydata.connectors import Capabilities, QueryResult, Table
from askmydata.harness.models import NonEmptyStr, Record


class Contract(Record):
    """Base of every agent input and output.

    Increase the version when a change breaks existing payloads.
    """

    contract_version: Literal[1] = 1


# --- Shared models ---


class BusinessDefinition(Record):
    """A business term and where its definition comes from."""

    term: NonEmptyStr
    definition: NonEmptyStr
    document: NonEmptyStr
    location: NonEmptyStr  # page or section


class DataContext(Record):
    """What is relevant to a question. Tables only contain their relevant columns."""

    data_source: NonEmptyStr
    tables: tuple[Table, ...] = ()
    definitions: tuple[BusinessDefinition, ...] = ()


class ExecutedQuery(Record):
    """A query that was run and its result, both taken from the tool call by code."""

    sql: NonEmptyStr
    result: QueryResult


# --- Discovery ---


class DiscoveryInput(Contract):
    question: NonEmptyStr


class DiscoveryOutput(Contract):
    """The context has no tables when nothing relevant was found."""

    context: DataContext


# --- SQL Analyst ---


class SQLAnalystInput(Contract):
    """`feedback` holds the validator's reasons when the supervisor reruns a rejected task."""

    task: NonEmptyStr
    context: DataContext
    capabilities: Capabilities
    feedback: tuple[NonEmptyStr, ...] = ()


class SQLAnalystOutput(Contract):
    """The final query of the task. Other queries are only in the trace."""

    query: ExecutedQuery
    analysis: NonEmptyStr


# --- Validator ---


class ValidatorInput(Contract):
    """The task can cover only a part of the question."""

    question: NonEmptyStr
    task: NonEmptyStr
    context: DataContext
    query: ExecutedQuery
    analysis: NonEmptyStr


class ValidatorOutput(Contract):
    verdict: Literal["valid", "invalid", "uncertain"]
    reasons: tuple[NonEmptyStr, ...] = Field(min_length=1)
