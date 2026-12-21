from collections.abc import Sequence
from typing import Protocol

from askmydata.errors import AskMyDataError
from askmydata.harness.models import (
    AssistantMessage,
    Message,
    NonEmptyStr,
    Record,
    TokenUsage,
    ToolSpec,
)


class LLMError(AskMyDataError):
    """The model call failed. Messages are written by the adapters, never by the provider."""

    code = "llm_error"
    user_message = "The language model could not be called."


class LLMConfigError(LLMError):
    """The adapter is not set up correctly (missing or invalid key): fix the configuration."""

    code = "llm_config"
    user_message = "The language model is not configured: check the API key and model settings."


class LLMUnavailableError(LLMError):
    """The provider could not be reached or is overloaded (network error, HTTP 429 or 5xx)."""

    code = "llm_unavailable"
    retryable = True
    user_message = "The language model is unavailable right now. Try again in a moment."


class LLMResponseError(LLMError):
    """The provider answered, but the reply cannot be used (malformed or unfinished)."""

    code = "llm_bad_response"
    retryable = True
    user_message = "The language model returned an unusable reply."


class LLMOutputLimitError(LLMResponseError):
    """The reply was cut off, likely at the output token limit (`max_output_tokens`).

    Not retried: the same messages with the same limit would be cut off again (ADR 0013).
    """

    code = "llm_output_limit"
    retryable = False
    user_message = "The language model's reply was too long and was cut off."


class LLMTimeoutError(LLMError):
    """The model did not answer within the loop's `llm_timeout`. A new call may be faster."""

    code = "llm_timeout"
    retryable = True
    user_message = "The language model took too long to answer. Try again in a moment."


class LLMResponse(Record):
    message: AssistantMessage
    usage: TokenUsage
    model: NonEmptyStr


class LLMAdapter(Protocol):
    async def complete(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec] = (),
        max_output_tokens: int | None = None,
    ) -> LLMResponse:
        """The model's reply to `messages`. `max_output_tokens` caps the length of the reply,
        so it fits the space the context window keeps for it (`ContextLimits`)."""
        ...
