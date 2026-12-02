import asyncio
import logging
from dataclasses import replace
from typing import Any, cast

import pytest
from pydantic import BaseModel, Field, field_validator

from askmydata.connectors import ConnectorError
from askmydata.harness.models import Observation, Record, ToolCall, ToolCallPayload
from askmydata.harness.tools import Tool, ToolError, ToolRegistry
from askmydata.llm import ToolSpec


class CountParams(Record):
    table: str = Field(description="Qualified table name, such as ecommerce.orders")
    limit: int = 10


class CountOutput(Record):
    table: str
    rows: int


calls: list[CountParams] = []


async def count_rows(params: CountParams) -> CountOutput:
    calls.append(params)
    if params.table == "missing":
        raise ToolError("Table missing does not exist")
    if params.table == "crash":
        raise RuntimeError("password=secret in a driver message")
    if params.table == "wrong_type":
        return cast(CountOutput, {"rows": 3})
    return CountOutput(table=params.table, rows=42)


COUNT = Tool(
    "count_rows", "Count the rows of a table.", CountParams, CountOutput, "read_data", count_rows
)


@pytest.fixture(autouse=True)
def reset_calls() -> None:
    calls.clear()


def run(call: ToolCall, registry: ToolRegistry | None = None) -> ToolCallPayload:
    return asyncio.run((registry or ToolRegistry([COUNT])).run(call))


def call(**arguments: Any) -> ToolCall:
    return ToolCall(id="c1", name="count_rows", arguments=arguments)


# --- Declaration ---


def test_specs_describe_the_tools_for_the_model() -> None:
    [spec] = ToolRegistry([COUNT]).specs()

    assert spec == ToolSpec(
        name="count_rows",
        description="Count the rows of a table.",
        parameters=CountParams.model_json_schema(),
    )
    assert spec.parameters["required"] == ["table"]


def test_empty_registry_has_no_specs() -> None:
    assert ToolRegistry().specs() == []


@pytest.mark.parametrize("name", ["", "count rows", "1count", "count-rows", "a" * 65, "drop;"])
def test_invalid_names_are_refused(name: str) -> None:
    with pytest.raises(ValueError, match="Invalid tool name"):
        ToolRegistry([replace(COUNT, name=name)])


def test_duplicate_names_are_refused() -> None:
    with pytest.raises(ValueError, match="already registered: count_rows"):
        ToolRegistry([COUNT, COUNT])


@pytest.mark.parametrize("permission", ["write_data", "file_system", "network", "shell", ""])
def test_only_read_tools_can_be_registered(permission: str) -> None:
    with pytest.raises(ValueError, match="Permission not allowed"):
        ToolRegistry([replace(COUNT, permission=cast(Any, permission))])


@pytest.mark.parametrize("description", ["", "   "])
def test_tools_need_a_description(description: str) -> None:
    with pytest.raises(ValueError, match="needs a description"):
        ToolRegistry([replace(COUNT, description=description)])


# --- Successful calls ---


def test_valid_call_returns_the_output_as_json() -> None:
    event = run(call(table="ecommerce.orders"))

    assert event.observation == Observation(
        call_id="c1",
        tool_name="count_rows",
        status="ok",
        output={"table": "ecommerce.orders", "rows": 42},
    )
    assert calls == [CountParams(table="ecommerce.orders", limit=10)]


def test_each_call_returns_a_trace_event() -> None:
    event = run(call(table="ecommerce.orders"))

    assert event.type == "tool_call"
    assert event.call == call(table="ecommerce.orders")
    assert event.duration_ms >= 0
    assert ToolCallPayload.model_validate_json(event.model_dump_json()) == event


# --- Errors become observations ---


def test_unknown_tool_lists_the_available_tools() -> None:
    event = run(ToolCall(id="c1", name="delete_rows"))

    assert event.observation.status == "error"
    assert event.observation.error == "Unknown tool 'delete_rows'. Available tools: count_rows"


def test_unknown_tool_on_an_empty_registry() -> None:
    event = run(ToolCall(id="c1", name="count_rows"), ToolRegistry())

    assert event.observation.error == "Unknown tool 'count_rows'. Available tools: none"


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({}, "table: Field required"),
        ({"table": 3}, "table: Input should be a valid string"),
        (
            {"table": "t", "limit": "many"},
            "limit: Input should be a valid integer, unable to parse string as an integer",
        ),
        ({"table": "t", "path": "/etc/passwd"}, "path: Extra inputs are not permitted"),
    ],
)
def test_invalid_arguments_are_refused_before_running(
    arguments: dict[str, Any], message: str
) -> None:
    event = run(call(**arguments))

    assert event.observation.status == "error"
    assert event.observation.error == f"Invalid arguments for 'count_rows': {message}"
    assert calls == []


def test_tool_error_message_is_sent_to_the_model() -> None:
    event = run(call(table="missing"))

    assert event.observation.status == "error"
    assert event.observation.error == "Table missing does not exist"


def test_tool_error_without_message_gets_a_default_one() -> None:
    async def fail(params: CountParams) -> CountOutput:
        raise ToolError

    event = run(call(table="t"), ToolRegistry([replace(COUNT, run=fail)]))

    assert event.observation.error == "Tool 'count_rows' failed"


def test_unexpected_exception_is_logged_but_not_sent_to_the_model(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.ERROR):
        event = run(call(table="crash"))

    assert event.observation.status == "error"
    assert event.observation.error == "Tool 'count_rows' failed because of an internal error"
    assert "secret" not in event.model_dump_json()
    assert "password=secret" in caplog.text


def test_invalid_output_is_refused(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.ERROR):
        event = run(call(table="wrong_type"))

    assert event.observation.status == "error"
    assert event.observation.error == "Tool 'count_rows' returned an invalid output"
    assert "returned an invalid output" in caplog.text


def test_output_of_another_type_is_refused() -> None:
    async def other(params: CountParams) -> CountOutput:
        return cast(CountOutput, CountParams(table="t"))

    event = run(call(table="t"), ToolRegistry([replace(COUNT, run=other)]))

    assert event.observation.error == "Tool 'count_rows' returned an invalid output"


def test_connector_error_message_is_sent_to_the_model() -> None:
    async def fail(params: CountParams) -> CountOutput:
        raise ConnectorError('column "prix" does not exist')

    event = run(call(table="t"), ToolRegistry([replace(COUNT, run=fail)]))

    assert event.observation.error == 'column "prix" does not exist'


def test_unexpected_error_while_validating_arguments_becomes_an_observation() -> None:
    class BrokenParams(Record):
        table: str

        @field_validator("table")
        @classmethod
        def _lookup(cls, value: str) -> str:
            raise KeyError(value)

    tool = Tool(
        "count_rows", "Count.", BrokenParams, CountOutput, "read_data", cast(Any, count_rows)
    )
    event = run(call(table="t"), ToolRegistry([cast(Tool[Any, Any], tool)]))

    assert event.observation.error == "Tool 'count_rows' failed because of an internal error"
    assert calls == []


def test_output_built_without_validation_is_checked() -> None:
    async def unchecked(params: CountParams) -> CountOutput:
        return CountOutput.model_construct(table="t", rows=cast(int, "many"))

    event = run(call(table="t"), ToolRegistry([replace(COUNT, run=unchecked)]))

    assert event.observation.error == "Tool 'count_rows' returned an invalid output"


def test_undeclared_output_fields_never_reach_the_model() -> None:
    class LeakyOutput(CountOutput):
        internal: str

    async def leaky(params: CountParams) -> CountOutput:
        return LeakyOutput(table="t", rows=1, internal="hidden-value")

    event = run(call(table="t"), ToolRegistry([replace(COUNT, run=leaky)]))

    assert event.observation.error == "Tool 'count_rows' returned an invalid output"
    assert "hidden-value" not in event.model_dump_json()


def test_output_that_cannot_become_json_is_refused() -> None:
    class AnyOutput(Record):
        value: Any

    async def opaque(params: CountParams) -> AnyOutput:
        return AnyOutput(value=object())

    tool = Tool("count_rows", "Count.", CountParams, AnyOutput, "read_data", opaque)
    event = run(call(table="t"), ToolRegistry([cast(Tool[Any, Any], tool)]))

    assert event.observation.error == "Tool 'count_rows' returned an invalid output"


@pytest.mark.parametrize("model", ["params", "output"])
def test_models_must_be_records(model: str) -> None:
    class Loose(BaseModel):
        table: str

    with pytest.raises(ValueError, match="must use Record models"):
        ToolRegistry([replace(cast(Any, COUNT), **{model: Loose})])


def test_text_from_the_model_is_cut_before_being_sent_back() -> None:
    long_name = "x" * 10_000
    unknown = run(ToolCall(id="c1", name=long_name))
    extra = run(call(table="t", **{"y" * 10_000: 1}))

    assert unknown.observation.error == f"Unknown tool '{'x' * 64}'. Available tools: count_rows"
    assert extra.observation.error == (
        f"Invalid arguments for 'count_rows': {'y' * 64}: Extra inputs are not permitted"
    )
