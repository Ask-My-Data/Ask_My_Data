"""Conversion between our messages and the JSON of the Gemini Interactions API."""

import json
from collections.abc import Sequence
from typing import Any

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
from askmydata.llm.base import LLMOutputLimitError, LLMResponse, LLMResponseError

PROVIDER = "gemini"
FINISHED_STATUSES = ("completed", "requires_action")
INCOMPLETE = "incomplete"
"""The status of a reply cut off by `max_output_tokens` (checked against the API, #22)."""


def build_request(
    model: str,
    messages: Sequence[Message],
    tools: Sequence[ToolSpec],
    max_output_tokens: int | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {"model": model, "store": False, "input": build_steps(messages)}
    system = [message.content for message in messages if isinstance(message, SystemMessage)]
    if system:
        body["system_instruction"] = "\n\n".join(system)
    if tools:
        body["tools"] = [declare_tool(tool) for tool in tools]
    if max_output_tokens is not None:
        body["generation_config"] = {"max_output_tokens": max_output_tokens}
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
        if status == INCOMPLETE:
            raise LLMOutputLimitError(
                "Gemini did not finish its reply (status: incomplete): the reply may have reached"
                " the output token limit (max_output_tokens, set from"
                " ContextLimits.reserved_output_tokens), which counts thinking tokens too"
            )
        raise LLMResponseError(f"Gemini did not finish its reply (status: {str(status)[:40]})")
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
        raise LLMResponseError(
            f"Gemini returned no text and no tool call (status: {str(status)[:40]})"
        )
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
