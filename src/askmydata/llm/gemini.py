import os
from typing import Any

import httpx
from pydantic import ValidationError

from askmydata.llm.base import LLMError
from askmydata.llm.models import LLMResponse, Message, ToolCall, ToolSpec, Usage

API_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
DEFAULT_MODEL = "gemini-3.5-flash-lite"


class GeminiAdapter:
    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_MODEL,
        client: httpx.Client | None = None,
        timeout: float = 60.0,
    ) -> None:
        self._api_key = api_key
        self.model = model
        self._client = client or httpx.Client(timeout=timeout)

    @classmethod
    def from_env(cls) -> "GeminiAdapter":
        api_key = os.environ.get("GEMINI_API_KEY")
        if not api_key:
            raise LLMError("GEMINI_API_KEY is not set")
        return cls(api_key, os.environ.get("GEMINI_MODEL", DEFAULT_MODEL))

    def complete(self, messages: list[Message], tools: list[ToolSpec] | None = None) -> LLMResponse:
        body = build_request(self.model, messages, tools or [])
        try:
            response = self._client.post(
                API_URL, json=body, headers={"x-goog-api-key": self._api_key}
            )
        except httpx.HTTPError as error:
            raise LLMError(f"Gemini request failed: {error}") from error
        if response.status_code != httpx.codes.OK:
            raise LLMError(
                f"Gemini returned HTTP {response.status_code}: {error_message(response)}"
            )
        try:
            return parse_response(response.json(), self.model)
        except (KeyError, TypeError, ValueError, ValidationError) as error:
            raise LLMError(f"Malformed Gemini response: {error}") from error


def build_request(model: str, messages: list[Message], tools: list[ToolSpec]) -> dict[str, Any]:
    body: dict[str, Any] = {"model": model, "store": False, "input": build_steps(messages)}
    system = [message.content for message in messages if message.role == "system"]
    if system:
        body["system_instruction"] = "\n\n".join(system)
    if tools:
        body["tools"] = [declare_tool(tool) for tool in tools]
    return body


def build_steps(messages: list[Message]) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    for message in messages:
        if message.role == "user":
            steps.append({"type": "user_input", "content": [text(message.content)]})
        elif message.role == "assistant":
            steps.extend({"type": "thought", "signature": sig} for sig in message.signatures)
            if message.content:
                steps.append({"type": "model_output", "content": [text(message.content)]})
            steps.extend(function_call_step(call) for call in message.tool_calls)
        elif message.role == "tool":
            steps.append(function_result_step(message))
    return steps


def text(value: str) -> dict[str, Any]:
    return {"type": "text", "text": value}


def function_call_step(call: ToolCall) -> dict[str, Any]:
    return {"type": "function_call", "id": call.id, "name": call.name, "arguments": call.arguments}


def function_result_step(message: Message) -> dict[str, Any]:
    if not message.tool_call_id:
        raise LLMError("A tool message needs a tool_call_id")
    step: dict[str, Any] = {
        "type": "function_result",
        "call_id": message.tool_call_id,
        "result": message.content,
    }
    if message.name:
        step["name"] = message.name
    return step


def declare_tool(tool: ToolSpec) -> dict[str, Any]:
    return {
        "type": "function",
        "name": tool.name,
        "description": tool.description,
        "parameters": tool.parameters,
    }


def parse_response(data: dict[str, Any], model: str) -> LLMResponse:
    texts: list[str] = []
    tool_calls: list[ToolCall] = []
    signatures: list[str] = []
    for step in data["steps"]:
        if step["type"] == "thought" and step.get("signature"):
            signatures.append(step["signature"])
        elif step["type"] == "model_output":
            texts.extend(block["text"] for block in step["content"] if block["type"] == "text")
        elif step["type"] == "function_call":
            tool_calls.append(
                ToolCall(id=step["id"], name=step["name"], arguments=step.get("arguments") or {})
            )
    usage = data.get("usage", {})
    return LLMResponse(
        content="".join(texts),
        tool_calls=tool_calls,
        signatures=signatures,
        usage=Usage(
            input_tokens=usage.get("total_input_tokens", 0),
            output_tokens=usage.get("total_output_tokens", 0)
            + usage.get("total_thought_tokens", 0),
        ),
        model=data.get("model", model),
        finish_reason=data.get("status"),
    )


def error_message(response: httpx.Response) -> str:
    try:
        return str(response.json()["error"]["message"])
    except (ValueError, KeyError, TypeError):
        return response.text
