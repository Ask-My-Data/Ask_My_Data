"""Reproducible fault injection for failure scenarios and the benchmark (#25, F04)."""

from askmydata.faults.errors import (
    InjectedAgentError,
    InjectedLLMTimeoutError,
    InjectedSourceUnavailableError,
    InjectedSQLError,
)
from askmydata.faults.injector import FaultInjector
from askmydata.faults.plan import ENV_VAR, FAULT_KINDS, Fault, FaultKind, FaultPlan
from askmydata.faults.wrappers import FaultyAgent, FaultyConnector, FaultyLLM, faulty_team

__all__ = [
    "ENV_VAR",
    "FAULT_KINDS",
    "Fault",
    "FaultInjector",
    "FaultKind",
    "FaultPlan",
    "FaultyAgent",
    "FaultyConnector",
    "FaultyLLM",
    "InjectedAgentError",
    "InjectedLLMTimeoutError",
    "InjectedSQLError",
    "InjectedSourceUnavailableError",
    "faulty_team",
]
