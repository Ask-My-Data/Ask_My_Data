"""Answer synthesis (#15): turns the outputs of a plan run into the final `Answer`.

Code collects the facts (results, SQL, verdicts, sources). The text is the analysis of the only
result when the plan ran one SQL step; otherwise one model call writes it from the question and
the facts, as JSON with one correction (ADR 0003, ADR 0010). The answer is recorded as an
`answer` event in the user's session.
"""

from collections.abc import Mapping
from importlib.resources import files

from askmydata.agents.base import RunContext
from askmydata.agents.supervisor.delegation import StepOutput
from askmydata.agents.supervisor.planning.plan import Plan
from askmydata.agents.supervisor.structured import InvalidReplyError, ask_json, read_json
from askmydata.agents.supervisor.synthesis.answer import (
    Answer,
    AnswerResult,
    AnswerSources,
    verification_of,
)
from askmydata.agents.supervisor.synthesis.facts import (
    collect_results,
    collect_sources,
    discovered_tables,
)
from askmydata.agents.supervisor.synthesis.request import synthesis_request
from askmydata.harness.loop import AgentLoop, LoopLimits
from askmydata.harness.models import AnswerPayload, AssistantMessage, NonEmptyStr, Record
from askmydata.harness.tools import ToolRegistry
from askmydata.harness.trace import EventLog
from askmydata.llm import LLMAdapter

AGENT_NAME = "supervisor"

SYNTHESIS_LIMITS = LoopLimits(max_iterations=1, max_tool_calls=0)
"""One model reply per attempt; synthesis has no tools."""


def synthesizer_prompt() -> str:
    path = files("askmydata.agents.supervisor.synthesis").joinpath("prompts/synthesizer.md")
    return path.read_text("utf-8")


class SynthesisReply(Record):
    """What the model returns: the text only. Facts are attached by code."""

    answer: NonEmptyStr


class InvalidAnswerError(InvalidReplyError):
    """The model's reply is not a valid answer. The message lists every problem."""

    code = "invalid_answer"


class Synthesizer:
    """Builds the final answer of a plan run. It keeps nothing between requests."""

    def __init__(self, llm: LLMAdapter, trace: EventLog) -> None:
        self.trace = trace
        self.loop = AgentLoop(
            AGENT_NAME,
            llm,
            ToolRegistry(),
            trace,
            SYNTHESIS_LIMITS,
            system_prompt=synthesizer_prompt(),
        )

    async def synthesize(
        self,
        question: str,
        data_source: str,
        plan: Plan,
        outputs: Mapping[str, StepOutput],
        context: RunContext,
    ) -> Answer:
        """Return the answer, or raise `AgentError`.

        `context` is the supervisor's own context: the `answer` event goes to its session, and
        a model call runs in a child session.
        """
        # Every sql_analyst step, with its analysis and the last verdict of its validator.
        results = collect_results(plan, outputs)
        sources = collect_sources(plan, outputs, data_source)
        if len(results) == 1:
            text = results[0].analysis
        else:
            text = await self._write(question, results, sources, outputs, context.child())
        answer = Answer(
            question=question,
            text=text,
            verification=verification_of(results),
            results=results,
            sources=sources,
        )
        payload = AnswerPayload(verification=answer.verification, answer=answer.traced())
        self.trace.record(context.session_id, AGENT_NAME, payload)
        return answer

    async def _write(
        self,
        question: str,
        results: tuple[AnswerResult, ...],
        sources: AnswerSources,
        outputs: Mapping[str, StepOutput],
        context: RunContext,
    ) -> str:
        tables = () if results else discovered_tables(outputs, sources.data_source)
        state = context.new_session()
        state.start_turn(synthesis_request(question, results, sources.definitions, tables))
        reply = await ask_json(
            self.loop, self.trace, state, parse_answer, what="answer", activity="synthesis"
        )
        return reply.answer


def parse_answer(reply: AssistantMessage) -> SynthesisReply:
    """Read the answer from the model's final message; a Markdown code fence is accepted."""
    return read_json(reply, SynthesisReply, InvalidAnswerError)
