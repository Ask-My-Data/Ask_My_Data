"""Messages of a conversation with a model, and the tool calls and observations they carry."""

from typing import Annotated, Literal, Self

from pydantic import Field, JsonValue, model_validator

from askmydata.harness.models.base import NonEmptyStr, Record

# --- Tool calls and observations ---


def _empty_object_schema() -> dict[str, JsonValue]:
    return {"type": "object", "properties": {}}


class ToolSpec(Record):
    """A tool as declared to the model: its parameters are a JSON schema."""

    name: NonEmptyStr
    description: NonEmptyStr
    parameters: dict[str, JsonValue] = Field(default_factory=_empty_object_schema)


class ToolCall(Record):
    """A request from the model to run a tool. The harness decides whether to run it."""

    id: NonEmptyStr
    name: NonEmptyStr
    arguments: dict[str, JsonValue] = Field(default_factory=dict)


class Observation(Record):
    """The result of a ToolCall. Tool errors are data, sent back to the model.

    `error_code` types a failure for the trace and the benchmark (`docs/errors.md`); only
    `error` is sent to the model.
    """

    call_id: NonEmptyStr
    tool_name: NonEmptyStr
    status: Literal["ok", "error"]
    output: JsonValue = None
    error: str | None = None
    error_code: NonEmptyStr | None = None

    @model_validator(mode="after")
    def _status_matches_content(self) -> Self:
        if self.status == "ok" and (self.error is not None or self.error_code is not None):
            raise ValueError("an 'ok' observation cannot carry an error")
        if self.status == "error" and not self.error:
            raise ValueError("an 'error' observation needs an error message")
        if self.status == "error" and self.output is not None:
            raise ValueError("an 'error' observation cannot carry an output")
        return self


# --- Messages ---


class SystemMessage(Record):
    role: Literal["system"] = "system"
    content: NonEmptyStr


class UserMessage(Record):
    role: Literal["user"] = "user"
    content: NonEmptyStr


class ProviderData(Record):
    """Opaque data an adapter must send back unchanged, such as Gemini thought signatures.

    Only the adapter of the matching provider reads it; the rest of the harness keeps it as is.
    """

    provider: NonEmptyStr
    data: JsonValue


class AssistantMessage(Record):
    """Model output: text, tool calls, or both. Without tool calls, it is the final answer."""

    role: Literal["assistant"] = "assistant"
    content: str | None = None
    tool_calls: tuple[ToolCall, ...] = ()
    provider_data: ProviderData | None = None

    @model_validator(mode="after")
    def _has_content_and_unique_call_ids(self) -> Self:
        if not self.content and not self.tool_calls:
            raise ValueError("an assistant message needs content or at least one tool call")
        ids = [call.id for call in self.tool_calls]
        if len(ids) != len(set(ids)):
            raise ValueError(f"duplicate tool call ids: {ids}")
        return self

    @property
    def is_final(self) -> bool:
        return not self.tool_calls


class ToolMessage(Record):
    """Carries one observation back to the model."""

    role: Literal["tool"] = "tool"
    observation: Observation


Message = Annotated[
    SystemMessage | UserMessage | AssistantMessage | ToolMessage,
    Field(discriminator="role"),
]
