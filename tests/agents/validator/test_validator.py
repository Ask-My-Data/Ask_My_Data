"""The Validator agent (#20): code checks, then one model call for the verdict."""

import asyncio
import json
import re
from pathlib import Path
from typing import Any

import pytest
from pydantic import JsonValue

from askmydata.agents import AgentError, RunContext
from askmydata.agents.base import Agent
from askmydata.agents.contracts import (
    BusinessDefinition,
    DataContext,
    ExecutedQuery,
    ValidatorInput,
    ValidatorOutput,
)
from askmydata.agents.validator import Validator, ValidatorReply
from askmydata.agents.validator.validator import validator_prompt
from askmydata.connectors import Capabilities, Column, QueryResult, Table
from askmydata.harness.models import (
    AssistantMessage,
    ErrorPayload,
    SessionStartedPayload,
    TokenUsage,
    UserMessage,
)
from askmydata.harness.trace import EventLog
from askmydata.llm import LLMResponse
from askmydata.llm.mock import MockAdapter

ORDERS = Table(name="ecommerce.orders", columns=(Column(name="customer_id", data_type="INTEGER"),))
ACTIVE = BusinessDefinition(
    term="Active customer",
    definition="A customer with at least one order in the period.",
    document="customer-kpis.md",
    location="Active customer",
)
SQL = "SELECT count(DISTINCT customer_id) AS n FROM ecommerce.orders"
VALID = {"verdict": "valid", "reasons": ["Counts each customer once over the whole period."]}
WRONG = {"verdict": "invalid", "reasons": ["Customers are counted once per order: use DISTINCT."]}


def request(sql: str = SQL, rows: tuple[tuple[JsonValue, ...], ...] = ((840,),)) -> ValidatorInput:
    return ValidatorInput(
        question="How many active customers did we have?",
        task="Count the active customers.",
        context=DataContext(data_source="ecommerce", tables=(ORDERS,), definitions=(ACTIVE,)),
        query=ExecutedQuery(sql=sql, result=QueryResult(columns=("n",), rows=rows)),
        analysis="There were 840 active customers.",
    )


def reply(content: dict[str, Any] | str) -> LLMResponse:
    text = content if isinstance(content, str) else json.dumps(content)
    return LLMResponse(message=AssistantMessage(content=text), usage=TokenUsage(), model="mock")


def capabilities(source: str) -> Capabilities:
    if source != "ecommerce":
        raise LookupError(source)
    return Capabilities(dialect="duckdb", supports_joins=True, max_rows=1000)


class Scenario:
    def __init__(self, tmp_path: Path, *replies: dict[str, Any] | str) -> None:
        self.model = MockAdapter([reply(content) for content in replies])
        self.trace = EventLog(tmp_path / "traces", {})
        self.validator = Validator(self.model, self.trace, capabilities)
        self.context = RunContext().child()

    def check(self, checked: ValidatorInput | None = None) -> ValidatorOutput:
        return asyncio.run(self.validator.run(checked or request(), self.context))

    def sent(self, call: int = 0) -> dict[str, Any]:
        """The JSON request of a model call."""
        [question] = [m for m in self.model.calls[call][0] if isinstance(m, UserMessage)][:1]
        loaded: dict[str, Any] = json.loads(question.content)
        return loaded


def test_validator_is_an_agent() -> None:
    agent: Agent[ValidatorInput, ValidatorOutput] = Validator(
        MockAdapter([]), EventLog(), capabilities
    )

    assert agent.name == "validator"


def test_a_correct_result_is_accepted(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path, VALID)

    output = scenario.check()

    assert output == ValidatorOutput(verdict="valid", reasons=tuple(VALID["reasons"]))
    assert len(scenario.model.calls) == 1
    assert scenario.model.calls[0][1] == []  # no tools


def test_a_wrong_result_is_rejected_with_the_models_reasons(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path, WRONG)

    output = scenario.check()

    assert output == ValidatorOutput(verdict="invalid", reasons=tuple(WRONG["reasons"]))


def test_an_uncertain_finding_caps_a_valid_verdict(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path, VALID)

    output = scenario.check(request(rows=()))

    assert output.verdict == "uncertain"
    assert output.reasons[0] == VALID["reasons"][0]
    assert output.reasons[1].startswith("The query returned no rows")
    assert scenario.sent()["code_checks"] == [
        {"severity": "uncertain", "reason": output.reasons[1]}
    ]


def test_a_finding_never_improves_an_invalid_verdict(tmp_path: Path) -> None:
    output = Scenario(tmp_path, WRONG).check(request(rows=()))

    assert output.verdict == "invalid"
    assert len(output.reasons) == 2  # the model's, then the finding's: both reach the feedback


def test_an_invalid_finding_rejects_without_a_model_call(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path)

    output = scenario.check(request("SELECT count(*) FROM ecommerce.customers"))

    assert output.verdict == "invalid"
    assert "ecommerce.customers" in output.reasons[0]
    assert scenario.model.calls == []


def test_the_model_sees_the_facts_and_a_bounded_sample_of_rows(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path, VALID)

    scenario.check(request(rows=tuple((i,) for i in range(50))))

    sent = scenario.sent()
    assert (sent["question"], sent["task"], sent["sql"]) == (
        "How many active customers did we have?",
        "Count the active customers.",
        SQL,
    )
    assert sent["tables"] == [
        {"name": "ecommerce.orders", "columns": [{"name": "customer_id", "type": "INTEGER"}]}
    ]
    assert sent["definitions"] == [{"term": ACTIVE.term, "definition": ACTIVE.definition}]
    assert (len(sent["rows"]), sent["row_count"]) == (20, 50)
    assert sent["code_checks"] == []


def test_a_query_that_reads_no_table_is_rejected_without_a_model_call(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path)

    output = scenario.check(request("SELECT 840 AS n"))

    assert output.verdict == "invalid"
    assert output.reasons == ("The query reads no table: its result does not come from the data.",)
    assert scenario.model.calls == []


def test_invisible_characters_reach_the_model_escaped(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path, VALID)
    hidden = "web\u200b\U000e0041"  # a zero-width space and a Unicode tag character

    scenario.check(request(rows=((hidden,),)))

    [message] = [m for m in scenario.model.calls[0][0] if isinstance(m, UserMessage)]
    assert message.content.isascii()
    assert "web\\u200b\\udb40\\udc41" in message.content
    assert scenario.sent()["rows"] == [[hidden]]


def test_the_run_is_a_child_session_in_the_trace(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path, VALID)

    scenario.check()

    events = scenario.trace.load(scenario.context.session_id)
    started = events[0].payload
    assert isinstance(started, SessionStartedPayload)
    assert (started.agent, started.parent_session_id) == (
        "validator",
        scenario.context.parent_session_id,
    )
    assert started.system_prompt == validator_prompt()


def test_an_invalid_reply_gets_one_correction(tmp_path: Path) -> None:
    scenario = Scenario(
        tmp_path, {"verdict": "maybe", "reasons": []}, "```json\n" + json.dumps(VALID) + "\n```"
    )

    output = scenario.check()

    assert output.verdict == "valid"
    errors = [e.payload for e in scenario.trace.load(scenario.context.session_id)]
    [rejected] = [p for p in errors if isinstance(p, ErrorPayload)]
    assert rejected.error_type == "InvalidVerdictError"
    assert "verdict" in rejected.message and "reasons" in rejected.message


@pytest.mark.parametrize(
    "replies",
    [
        ("not json", "still not json"),  # invalid after the correction
        ("not json",),  # the model call fails on the correction
        (),  # the first model call fails
    ],
)
def test_the_run_fails_explicitly(tmp_path: Path, replies: tuple[str, ...]) -> None:
    with pytest.raises(AgentError):
        Scenario(tmp_path, *replies).check()


def test_an_unknown_data_source_fails_before_any_model_call(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path, VALID)
    other = request().model_copy(
        update={"context": DataContext(data_source="crm", tables=(ORDERS,))}
    )

    with pytest.raises(AgentError, match="unknown data source 'crm'"):
        scenario.check(other)
    assert scenario.model.calls == []


def test_the_prompt_example_is_a_valid_reply() -> None:
    examples = re.findall(r"^\{\"verdict\".*\}$", validator_prompt(), re.MULTILINE)

    assert len(examples) == 2
    for example in examples:
        ValidatorReply.model_validate_json(example.replace('"..."', '"A reason."'))
