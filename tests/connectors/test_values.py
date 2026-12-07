import json
from collections.abc import Iterator, Mapping, Sequence
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from fractions import Fraction
from itertools import islice
from uuid import UUID

import pytest
from pydantic import JsonValue

from askmydata.connectors import ConnectorError, ConnectorLimits, QueryResult, to_json_value
from askmydata.connectors.values import FETCH_BATCH_ROWS, MAX_DEPTH, ResultCollector


class Color(Enum):
    RED = "red"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        (True, True),
        (42, 42),
        (10**120, str(10**120)),
        ("text", "text"),
        (1.5, 1.5),
        (float("nan"), None),
        (float("inf"), None),
        (float("-inf"), None),
        (Fraction(1, 4), 0.25),
        (Decimal("12.50"), 12.5),
        (Decimal("9.99"), 9.99),
        (Decimal("1284"), 1284),
        (Decimal(2**53 + 1), 2**53 + 1),
        (Decimal("1234567890123456.78"), "1234567890123456.78"),
        (Decimal("1e-400"), "1E-400"),
        (Decimal("1e400"), "1E+400"),
        (Decimal("NaN"), None),
        (Decimal("sNaN"), None),
        (Decimal("Infinity"), None),
        (date(2025, 1, 31), "2025-01-31"),
        (datetime(2025, 1, 31, 8, 30), "2025-01-31T08:30:00"),
        (time(8, 30), "08:30:00"),
        (timedelta(hours=-1), -3600.0),
        (b"\x01\xff", "01ff"),
        (bytearray(b"\x01"), "01"),
        (memoryview(b"\x01"), "01"),
        (UUID("12345678-1234-5678-1234-567812345678"), "12345678-1234-5678-1234-567812345678"),
        (Color.RED, "red"),
        ("a\ud800b", "a?b"),
        ([1, float("nan")], [1, None]),
        ((Decimal("1"), "a"), [1, "a"]),
        ({"c", "a", "b"}, ["a", "b", "c"]),
        ({"total": float("inf"), 1: "x"}, {"total": None, "1": "x"}),
        ({"\ud800": 1}, {"?": 1}),
    ],
)
def test_converts_driver_values(value: object, expected: JsonValue) -> None:
    assert json.dumps(to_json_value(value)) == json.dumps(expected)


def test_converted_text_can_be_written_to_json() -> None:
    result = QueryResult(columns=("c",), rows=((to_json_value("bad \ud800 text"),),))
    assert QueryResult.model_validate_json(result.model_dump_json()) == result


def test_converted_values_are_accepted_by_query_result() -> None:
    raw = (Decimal("9.99"), float("nan"), date(2025, 1, 1))
    result = QueryResult(columns=("a", "b", "c"), rows=(tuple(to_json_value(v) for v in raw),))
    assert result.rows == ((9.99, None, "2025-01-01"),)


def test_rejects_values_nested_too_deeply() -> None:
    deep: list[object] = []
    current = deep
    for _ in range(MAX_DEPTH + 1):
        inner: list[object] = []
        current.append(inner)
        current = inner
    with pytest.raises(ConnectorError, match="nested deeper"):
        to_json_value(deep)


def test_rejects_self_referencing_values() -> None:
    loop: list[object] = []
    loop.append(loop)
    with pytest.raises(ConnectorError, match="nested deeper"):
        to_json_value(loop)


def test_rejects_keys_that_collide_after_conversion() -> None:
    with pytest.raises(ConnectorError, match="Duplicate key"):
        to_json_value({1: "a", "1": "b"})


def test_rejects_iterators() -> None:
    with pytest.raises(ConnectorError, match="Iterators"):
        to_json_value(item for item in [1])


class Unprintable:
    def __str__(self) -> str:
        raise RuntimeError("boom")


class BrokenMapping(Mapping[str, int]):
    def __getitem__(self, key: str) -> int:
        raise RuntimeError("boom")

    def __iter__(self) -> Iterator[str]:
        raise RuntimeError("boom")

    def __len__(self) -> int:
        return 1


class BrokenList(list[int]):
    def __iter__(self) -> Iterator[int]:
        raise RuntimeError("boom")


@pytest.mark.parametrize(
    "value",
    [Unprintable(), BrokenMapping(), BrokenList(), Fraction(10**400, 3), 10**5000],
    ids=["unprintable", "broken-mapping", "broken-list", "fraction-overflow", "huge-integer"],
)
def test_wraps_every_conversion_failure_in_connector_error(value: object) -> None:
    with pytest.raises(ConnectorError, match="Cannot convert"):
        to_json_value(value)


def collect(columns: list[str], rows: Sequence[Sequence[object]], **limits: int) -> QueryResult:
    result = ResultCollector(columns, ConnectorLimits(**limits))
    batches = iter(rows)
    while (size := result.next_batch_size()) and (batch := list(islice(batches, size))):
        result.add(batch)
    return result.result()


NUMBERS = [(n,) for n in range(100)]


def size_of(columns: list[str], rows: Sequence[Sequence[object]]) -> int:
    return len(json.dumps(columns)) + len(json.dumps(rows))


@pytest.mark.parametrize("rows", [1, 2, 3, 30, 60])
def test_the_size_limit_counts_the_columns_and_rows_as_json(rows: int) -> None:
    result = collect(["n"], NUMBERS, max_result_chars=size_of(["n"], NUMBERS[:rows]))

    assert result.rows == tuple(NUMBERS[:rows])
    assert result.truncated


@pytest.mark.parametrize("rows", [2, 3, 30, 60])
def test_one_character_less_drops_the_last_row(rows: int) -> None:
    result = collect(["n"], NUMBERS, max_result_chars=size_of(["n"], NUMBERS[:rows]) - 1)

    assert result.rows == tuple(NUMBERS[: rows - 1])


def test_non_ascii_text_counts_as_the_escaped_json_the_model_receives() -> None:
    rows = [("😀" * 10,), ("😀" * 10,)]

    result = collect(["t"], rows, max_result_chars=size_of(["t"], rows[:1]))

    assert (len(result.rows), result.truncated) == (1, True)
    assert size_of(["t"], rows[:1]) > 120


def test_one_row_larger_than_the_size_limit_is_refused() -> None:
    with pytest.raises(ConnectorError, match="One row is longer than 20 characters"):
        collect(["t"], [("x" * 50,)], max_result_chars=20)


def test_column_names_larger_than_the_size_limit_are_refused() -> None:
    with pytest.raises(ConnectorError, match="column names are longer than 20 characters"):
        collect(["x" * 50], [], max_result_chars=20)


@pytest.mark.parametrize(("rows", "truncated"), [(9, False), (10, False), (11, True), (100, True)])
def test_rows_are_cut_at_max_rows_and_say_so(rows: int, truncated: bool) -> None:
    result = collect(["n"], NUMBERS[:rows], max_rows=10)

    assert (len(result.rows), result.truncated) == (min(rows, 10), truncated)


def test_rows_are_fetched_in_small_batches() -> None:
    sizes: list[int] = []
    result = ResultCollector(["n"], ConnectorLimits())
    while size := result.next_batch_size():
        sizes.append(size)
        result.add(NUMBERS[:size])
        if len(sizes) == 3:
            break

    assert sizes == [FETCH_BATCH_ROWS] * 3
