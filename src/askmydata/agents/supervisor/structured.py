"""Structured replies of the supervisor's model: one JSON object in the final message (ADR 0003).

Shared by the planner and the synthesizer. An invalid reply is recorded as an `error` event and
sent back to the model with the list of problems, for one correction; a second invalid reply, a
failed model call or a run that stops without a reply raises `AgentError`.
"""

import re
from collections.abc import Callable

from pydantic import BaseModel, ValidationError

from askmydata.agents.base import AgentError
from askmydata.errors import AskMyDataError
from askmydata.harness.loop import AgentLoop
from askmydata.harness.models import AssistantMessage, ErrorPayload, SessionState
from askmydata.harness.trace import EventLog
from askmydata.llm import LLMError

MAX_CORRECTIONS = 1
"""Correction attempts after an invalid reply, as for every agent (docs/agent-contracts.md)."""

MAX_ERROR_MESSAGE = 500
"""Reply errors quote text written by the model: keep them short in the trace."""

FENCE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL)


class InvalidReplyError(AskMyDataError, ValueError):
    """The model's reply does not follow the expected format. The message lists every problem."""

    code = "invalid_reply"
    retryable = True
    user_message = "The language model's reply did not follow the expected format."


def read_json[T: BaseModel](
    reply: AssistantMessage, model: type[T], error: type[InvalidReplyError]
) -> T:
    """Parse the final message as `model`; a Markdown code fence is accepted."""
    text = (reply.content or "").strip()
    fenced = FENCE.match(text)
    if fenced:
        text = fenced.group(1)
    try:
        return model.model_validate_json(text)
    except ValidationError as invalid:
        raise error(_describe(invalid)) from None


async def ask_json[T](
    loop: AgentLoop,
    trace: EventLog,
    state: SessionState,
    parse: Callable[[AssistantMessage], T],
    *,
    what: str,
    activity: str,
) -> T:
    """Run the model on the started turn of `state` and return its parsed reply.

    `what` names the expected reply ("plan") and `activity` the run ("planning") in errors.
    """
    corrections = 0
    while True:
        reply = await _reply(loop, state, what, activity)
        try:
            return parse(reply)
        except InvalidReplyError as error:
            message = str(error)[:MAX_ERROR_MESSAGE]
            rejected = ErrorPayload(
                error_type=type(error).__name__, message=message, code=error.code
            )
            trace.record(state.id, loop.agent, rejected)
            if corrections == MAX_CORRECTIONS:
                raise AgentError(f"no valid {what} after correction: {message}") from error
            corrections += 1
            state.start_turn(correction_request(what, message))


def correction_request(what: str, errors: str) -> str:
    return (
        f"Your {what} is invalid: {errors}\n"
        f"Reply with the corrected {what} only, as one JSON object that follows the rules."
    )


async def _reply(
    loop: AgentLoop, state: SessionState, what: str, activity: str
) -> AssistantMessage:
    try:
        stop_reason = await loop.run(state)
    except LLMError as error:
        raise AgentError(f"the {activity} model call failed: {error}") from error
    reply = state.messages[-1]
    if stop_reason != "final_answer" or not isinstance(reply, AssistantMessage):
        raise AgentError(f"{activity} stopped without a {what} ({stop_reason})")
    return reply


def _describe(error: ValidationError) -> str:
    problems = []
    for item in error.errors(include_url=False):
        location = ".".join(str(part) for part in item["loc"])
        message = item["msg"].removeprefix("Value error, ")
        problems.append(f"{location}: {message}" if location else message)
    return "; ".join(problems)
