import pytest
from pydantic import ValidationError

from askmydata.harness.models import AssistantMessage, ProviderData, TokenUsage, ToolCall, ToolSpec
from askmydata.llm import LLMResponse


def test_response_json_round_trip() -> None:
    response = LLMResponse(
        message=AssistantMessage(
            tool_calls=(ToolCall(id="call_1", name="count_orders", arguments={"year": 2025}),),
            provider_data=ProviderData(provider="gemini", data={"steps": [{"type": "thought"}]}),
        ),
        usage=TokenUsage(input_tokens=10, output_tokens=5),
        model="gemini-test",
    )
    assert LLMResponse.model_validate_json(response.model_dump_json()) == response


def test_tool_spec_defaults_to_an_empty_object_schema() -> None:
    spec = ToolSpec(name="list_tables", description="List tables")
    assert spec.parameters == {"type": "object", "properties": {}}


def test_tool_spec_rejects_empty_name() -> None:
    with pytest.raises(ValidationError):
        ToolSpec(name="", description="List tables")
