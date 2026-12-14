import re
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from askmydata.agents.contracts import (
    Contract,
    DiscoveryInput,
    DiscoveryOutput,
    SQLAnalystInput,
    SQLAnalystOutput,
    ValidatorInput,
    ValidatorOutput,
)

CONTRACTS: list[type[Contract]] = [
    DiscoveryInput,
    DiscoveryOutput,
    SQLAnalystInput,
    SQLAnalystOutput,
    ValidatorInput,
    ValidatorOutput,
]

DOC = Path(__file__).parents[2] / "docs" / "agent-contracts.md"
EXAMPLES: dict[str, str] = dict(
    re.findall(r"^### `(\w+)`\n+```json\n(.*?)^```", DOC.read_text("utf-8"), re.M | re.S)
)


def example(contract: type[Contract]) -> dict[str, Any]:
    """The documented example of a contract, as JSON data that a test can modify."""
    return contract.model_validate_json(EXAMPLES[contract.__name__]).model_dump(mode="json")


def test_every_contract_has_an_example() -> None:
    assert list(EXAMPLES) == [contract.__name__ for contract in CONTRACTS]
    assert set(Contract.__subclasses__()) == set(CONTRACTS)


@pytest.mark.parametrize("contract", CONTRACTS)
def test_example_json_round_trip(contract: type[Contract]) -> None:
    payload = contract.model_validate_json(EXAMPLES[contract.__name__])

    assert contract.model_validate_json(payload.model_dump_json()) == payload


@pytest.mark.parametrize("contract", CONTRACTS)
def test_unknown_version_is_rejected(contract: type[Contract]) -> None:
    with pytest.raises(ValidationError, match="literal_error"):
        contract.model_validate({**example(contract), "contract_version": 2})


@pytest.mark.parametrize("contract", CONTRACTS)
def test_unknown_field_is_rejected(contract: type[Contract]) -> None:
    with pytest.raises(ValidationError, match="extra_forbidden"):
        contract.model_validate({**example(contract), "unknown": 1})


@pytest.mark.parametrize(
    ("contract", "field"),
    [
        (contract, field)
        for contract in CONTRACTS
        for field, info in contract.model_fields.items()
        if info.is_required()
    ],
)
def test_missing_field_is_rejected(contract: type[Contract], field: str) -> None:
    payload = example(contract)
    del payload[field]

    with pytest.raises(ValidationError, match="missing"):
        contract.model_validate(payload)


@pytest.mark.parametrize(
    ("contract", "change", "error"),
    [
        (DiscoveryInput, {"question": ""}, "string_too_short"),
        (DiscoveryOutput, {"context": {"data_source": ""}}, "string_too_short"),
        (SQLAnalystInput, {"task": ""}, "string_too_short"),
        (SQLAnalystOutput, {"analysis": ""}, "string_too_short"),
        (SQLAnalystOutput, {"query": {"sql": "", "result": {"columns": []}}}, "string_too_short"),
        (
            SQLAnalystOutput,
            {"query": {"sql": "SELECT 1", "result": {"columns": ["a", "b"], "rows": [[1]]}}},
            "one value per column",
        ),
        (ValidatorInput, {"question": ""}, "string_too_short"),
        (ValidatorOutput, {"verdict": "maybe"}, "literal_error"),
        (ValidatorOutput, {"reasons": []}, "too_short"),
        (ValidatorOutput, {"reasons": [""]}, "string_too_short"),
    ],
)
def test_invalid_value_is_rejected(
    contract: type[Contract], change: dict[str, Any], error: str
) -> None:
    with pytest.raises(ValidationError, match=error):
        contract.model_validate({**example(contract), **change})


def test_sql_analyst_feedback_is_optional() -> None:
    # Only reruns of a rejected task carry the validator's reasons (#14).
    assert SQLAnalystInput.model_validate(example(SQLAnalystInput)).feedback == ()


def test_business_definition_requires_its_source() -> None:
    payload = example(DiscoveryOutput)
    del payload["context"]["definitions"][0]["document"]

    with pytest.raises(ValidationError, match="missing"):
        DiscoveryOutput.model_validate(payload)


def test_empty_results_are_valid() -> None:
    nothing_found = DiscoveryOutput.model_validate({"context": {"data_source": "ecommerce"}})
    assert nothing_found.context.tables == ()

    payload = example(SQLAnalystOutput)
    payload["query"]["result"]["rows"] = []
    assert SQLAnalystOutput.model_validate(payload).query.result.rows == ()
