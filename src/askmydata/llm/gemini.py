import json
import os
from collections.abc import Sequence
from typing import Any

import httpx
from pydantic import ValidationError

from askmydata.harness.models import (
    AssistantMessage,
    Message,
    Observation,
    ProviderData,
    SystemMessage,
    TokenUsage,
    ToolCall,
    ToolMessage,
    ToolSpec,
    UserMessage,
)
from askmydata.llm.base import LLMError, LLMResponse

API_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
DEFAULT_MODEL = "gemini-3.5-flash-lite"
PROVIDER = "gemini"
FINISHED_STATUSES = ("completed", "requires_action")
MAX_MESSAGE = 200


class GeminiAdapter:
    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_MODEL,
        client: httpx.AsyncClient | None = None,
        timeout: float = 60.0,
    ) -> None:
        # httpx includes invalid header values in its errors, which would expose the key.
        api_key = api_key.strip()
        if not api_key or not api_key.isascii() or not api_key.isprintable():
            raise LLMError("The Gemini API key is empty or contains invalid characters")
        self._api_key = api_key
        self.model = model
        self._client = client or httpx.AsyncClient(timeout=timeout)

    @classmethod
    def from_env(cls) -> "GeminiAdapter":
        api_key = os.environ.get("GEMINI_API_KEY")
        if not api_key:
            raise LLMError("GEMINI_API_KEY is not set")
        return cls(api_key, os.environ.get("GEMINI_MODEL", DEFAULT_MODEL))

    async def complete(
        self, messages: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> LLMResponse:
        body = build_request(self.model, messages, tools)
        try:
            response = await self._client.post(
                API_URL, json=body, headers={"x-goog-api-key": self._api_key}
            )
        except httpx.HTTPError as error:
            raise LLMError(f"Gemini request failed: {type(error).__name__}") from error
        if response.status_code != httpx.codes.OK:
            raise LLMError(
                f"Gemini returned HTTP {response.status_code}: {error_message(response)}"
            )
        try:
            return parse_response(response.json(), self.model)
        except (KeyError, TypeError, ValueError, ValidationError) as error:
            raise LLMError(f"Malformed Gemini response: {describe(error)}") from error

    async def aclose(self) -> None:
        await self._client.aclose()


def build_request(
    model: str, messages: Sequence[Message], tools: Sequence[ToolSpec]
) -> dict[str, Any]:
    body: dict[str, Any] = {"model": model, "store": False, "input": build_steps(messages)}
    system = [message.content for message in messages if isinstance(message, SystemMessage)]
    if system:
        body["system_instruction"] = "\n\n".join(system)
    if tools:
        body["tools"] = [declare_tool(tool) for tool in tools]
    return body


def build_steps(messages: Sequence[Message]) -> list[Any]:
    steps: list[Any] = []
    for message in messages:
        if isinstance(message, UserMessage):
            steps.append({"type": "user_input", "content": [text(message.content)]})
        elif isinstance(message, AssistantMessage):
            steps.extend(assistant_steps(message))
        elif isinstance(message, ToolMessage):
            steps.append(function_result_step(message.observation))
    return steps


def assistant_steps(message: AssistantMessage) -> list[Any]:
    data = message.provider_data
    if data is not None and data.provider == PROVIDER and isinstance(data.data, dict):
        raw_steps = data.data.get("steps")
        if isinstance(raw_steps, list):
            return raw_steps
    steps: list[Any] = []
    if message.content:
        steps.append({"type": "model_output", "content": [text(message.content)]})
    steps.extend(function_call_step(call) for call in message.tool_calls)
    return steps


def text(value: str) -> dict[str, Any]:
    return {"type": "text", "text": value}


def function_call_step(call: ToolCall) -> dict[str, Any]:
    return {"type": "function_call", "id": call.id, "name": call.name, "arguments": call.arguments}


def function_result_step(observation: Observation) -> dict[str, Any]:
    step: dict[str, Any] = {
        "type": "function_result",
        "call_id": observation.call_id,
        "name": observation.tool_name,
    }
    if observation.status == "error":
        step["result"] = observation.error
        step["is_error"] = True
    elif isinstance(observation.output, str):
        step["result"] = observation.output
    else:
        step["result"] = json.dumps(observation.output)
    return step


def declare_tool(tool: ToolSpec) -> dict[str, Any]:
    return {
        "type": "function",
        "name": tool.name,
        "description": tool.description,
        "parameters": tool.parameters,
    }


def parse_response(data: dict[str, Any], model: str) -> LLMResponse:
    status = data["status"]
    if status not in FINISHED_STATUSES:
        raise LLMError(f"Gemini did not finish its reply (status: {str(status)[:40]})")
    steps = data["steps"]
    texts: list[str] = []
    tool_calls: list[ToolCall] = []
    for step in steps:
        if step["type"] == "model_output":
            texts.extend(block["text"] for block in step["content"] if block["type"] == "text")
        elif step["type"] == "function_call":
            tool_calls.append(
                ToolCall(id=step["id"], name=step["name"], arguments=step.get("arguments") or {})
            )
    content = "".join(texts)
    if not content and not tool_calls:
        raise LLMError(f"Gemini returned no text and no tool call (status: {str(status)[:40]})")
    usage = data["usage"]
    return LLMResponse(
        message=AssistantMessage(
            content=content or None,
            tool_calls=tuple(tool_calls),
            provider_data=ProviderData(provider=PROVIDER, data={"steps": steps}),
        ),
        usage=TokenUsage(
            input_tokens=usage["total_input_tokens"],
            output_tokens=usage["total_output_tokens"] + usage.get("total_thought_tokens", 0),
        ),
        model=data.get("model") or model,
    )


def error_message(response: httpx.Response) -> str:
    """The API's own error message, shortened. The raw body is never quoted: it may echo data."""
    try:
        return str(response.json()["error"]["message"])[:MAX_MESSAGE]
    except (ValueError, KeyError, TypeError):
        return "no error message"


def describe(error: Exception) -> str:
    """Where the response is malformed, without quoting it: it may contain data."""
    if isinstance(error, ValidationError):
        return "; ".join(
            f"{'.'.join(map(str, item['loc']))}: {item['type']}"
            for item in error.errors(include_input=False, include_url=False)
        )[:MAX_MESSAGE]
    if isinstance(error, KeyError):
        return f"missing field {str(error)[:MAX_MESSAGE]}"
    return type(error).__name__
