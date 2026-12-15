"""Validator (#20): checks that a SQL result answers its task, then returns a verdict.

Code checks run first (`checks`, ADR 0011). An `invalid` finding rejects the result without a
model call. Otherwise one model call, without tools, judges the result against the question,
schema and business definitions, and replies `{"verdict": ..., "reasons": [...]}` (ADR 0003),
with one correction. An `uncertain` finding caps the verdict: code can make a verdict worse,
never better. See `docs/validator.md`.
"""

from collections.abc import Sequence
from importlib.resources import files
from typing import Literal

from pydantic import Field

from askmydata.agents.base import AgentError, RunContext
from askmydata.agents.contracts import ValidatorInput, ValidatorOutput
from askmydata.agents.supervisor.delegation import CapabilitiesLookup
from askmydata.agents.supervisor.structured import InvalidReplyError, ask_json, read_json
from askmydata.agents.validator.checks import Finding, run_checks
from askmydata.agents.validator.request import validation_request
from askmydata.harness.loop import AgentLoop, LoopLimits
from askmydata.harness.models import AssistantMessage, NonEmptyStr, Record
from askmydata.harness.tools import ToolRegistry
from askmydata.harness.trace import EventLog
from askmydata.llm import LLMAdapter

AGENT_NAME = "validator"

VALIDATOR_LIMITS = LoopLimits(max_iterations=1, max_tool_calls=0)
"""One model reply per attempt; the validator has no tools."""

MAX_REASONS = 5
"""Reasons the model may give: they become the SQL Analyst's feedback on a rejection."""


def validator_prompt() -> str:
    return files("askmydata.agents.validator").joinpath("prompts/validator.md").read_text("utf-8")


class ValidatorReply(Record):
    """What the model returns. The final verdict also depends on the code checks."""

    verdict: Literal["valid", "invalid", "uncertain"]
    reasons: tuple[NonEmptyStr, ...] = Field(min_length=1, max_length=MAX_REASONS)


class InvalidVerdictError(InvalidReplyError):
    """The model's reply is not a valid verdict. The message lists every problem."""


class Validator:
    """Checks SQL results. It keeps nothing between requests, so several can run at once.

    `capabilities_for` gives the dialect of a data source, to read the query as it ran.
    """

    name = AGENT_NAME

    def __init__(
        self, llm: LLMAdapter, trace: EventLog, capabilities_for: CapabilitiesLookup
    ) -> None:
        self.trace = trace
        self.capabilities_for = capabilities_for
        self.loop = AgentLoop(
            AGENT_NAME,
            llm,
            ToolRegistry(),
            trace,
            VALIDATOR_LIMITS,
            system_prompt=validator_prompt(),
        )

    async def run(self, request: ValidatorInput, context: RunContext) -> ValidatorOutput:
        """Return the verdict on the result of `request`, or raise `AgentError`."""
        findings = run_checks(request, self._dialect(request.context.data_source))
        rejections = tuple(f.reason for f in findings if f.severity == "invalid")
        if rejections:
            return ValidatorOutput(verdict="invalid", reasons=rejections)

        state = context.new_session()
        state.start_turn(validation_request(request, findings))
        reply = await ask_json(
            self.loop, self.trace, state, parse_verdict, what="verdict", activity="validation"
        )
        return combine(reply, findings)

    def _dialect(self, data_source: str) -> str:
        try:
            return self.capabilities_for(data_source).dialect
        except LookupError as error:
            raise AgentError(f"unknown data source {data_source!r}") from error


def combine(reply: ValidatorReply, findings: Sequence[Finding]) -> ValidatorOutput:
    """The model's verdict, capped at `uncertain` by any `uncertain` finding.

    The findings' reasons are added after the model's, so they reach the answer and, on a
    rejection, the SQL Analyst's feedback.
    """
    doubts = tuple(f.reason for f in findings if f.severity == "uncertain")
    verdict = "uncertain" if doubts and reply.verdict == "valid" else reply.verdict
    reasons = tuple(dict.fromkeys(reply.reasons + doubts))
    return ValidatorOutput(verdict=verdict, reasons=reasons)


def parse_verdict(reply: AssistantMessage) -> ValidatorReply:
    """Read the verdict from the model's final message; a Markdown code fence is accepted."""
    return read_json(reply, ValidatorReply, InvalidVerdictError)
