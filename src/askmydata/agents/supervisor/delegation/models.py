"""The agent team, the limits of a run and the types shared by the delegation modules."""

from collections.abc import Callable
from dataclasses import dataclass

from pydantic import Field

from askmydata.agents.base import Agent
from askmydata.agents.contracts import (
    DiscoveryInput,
    DiscoveryOutput,
    SQLAnalystInput,
    SQLAnalystOutput,
    ValidatorInput,
    ValidatorOutput,
)
from askmydata.connectors import Capabilities
from askmydata.harness.models import Record

DEFAULT_MAX_DEPTH = 2
"""Agents do not delegate today (depth 1); the limit stops any future delegation loop."""

DEFAULT_MAX_PARALLEL = 4
"""Agents running at once for one question, to bound concurrent model calls."""

DEFAULT_MAX_RUNS_PER_INPUT = 2
"""Runs in a row of one step with the same input, when its agent raises `AgentError`: one retry.

A rerun after a rejection has a new input (with `feedback`), so it starts a new count.
"""

DEFAULT_MAX_VALIDATION_ROUNDS = 2
"""Verdicts of the validator on one SQL result, the first check included: one rerun.

Only `invalid` verdicts lead to another round. A validator `AgentError` is not a round: it is
retried within the round (`max_runs_per_input`).
"""

DEFAULT_MAX_RETRIES = 4
"""Retries and reruns in the whole plan, all steps together, so a long plan cannot multiply its
cost. Checked after the step's own limit: a failure that fails anyway uses nothing."""

StepOutput = DiscoveryOutput | SQLAnalystOutput | ValidatorOutput

CapabilitiesLookup = Callable[[str], Capabilities]
"""Returns the capabilities of a data source by name, or raises `LookupError`.

Given by the application (connector registry), so the supervisor never depends on a connector.
"""


class DelegationLimits(Record):
    max_depth: int = Field(default=DEFAULT_MAX_DEPTH, ge=1)
    max_parallel: int = Field(default=DEFAULT_MAX_PARALLEL, ge=1)
    max_runs_per_input: int = Field(default=DEFAULT_MAX_RUNS_PER_INPUT, ge=1)
    max_validation_rounds: int = Field(default=DEFAULT_MAX_VALIDATION_ROUNDS, ge=1)
    max_retries: int = Field(default=DEFAULT_MAX_RETRIES, ge=0)


@dataclass(frozen=True)
class AgentTeam:
    """The specialized agents the supervisor delegates to."""

    discovery: Agent[DiscoveryInput, DiscoveryOutput]
    sql_analyst: Agent[SQLAnalystInput, SQLAnalystOutput]
    validator: Agent[ValidatorInput, ValidatorOutput]
