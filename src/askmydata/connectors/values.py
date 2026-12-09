import json
import math
from collections.abc import Iterator, Mapping, Sequence
from datetime import date, time, timedelta
from decimal import Decimal
from enum import Enum
from numbers import Integral, Real

from pydantic import JsonValue

from askmydata.connectors.base import ConnectorError, ConnectorLimits, QueryResult

MAX_DEPTH = 100
MAX_INTEGER_DIGITS = 100
FETCH_BATCH_ROWS = 25


class ResultCollector:
    """Rows of a query, fetched in batches and kept until `max_rows` or `max_result_chars`.

    Sizes count the JSON the model receives, non-ASCII characters escaped (an emoji counts 12).
    """

    def __init__(self, columns: Sequence[str], limits: ConnectorLimits) -> None:
        self._columns = tuple(columns)
        self._limits = limits
        self._rows: list[tuple[JsonValue, ...]] = []
        self._truncated = False
        self._size = len(json.dumps(self._columns))
        if self._size > limits.max_result_chars:
            raise ConnectorError(
                f"The column names are longer than {limits.max_result_chars} characters:"
                " select fewer columns"
            )

    def next_batch_size(self) -> int:
        """Rows to fetch next, 0 once the result is complete: one row past `max_rows` means more."""
        if self._truncated:
            return 0
        return min(FETCH_BATCH_ROWS, self._limits.max_rows + 1 - len(self._rows))

    def add(self, rows: Sequence[Sequence[object]]) -> None:
        for row in rows:
            if len(self._rows) == self._limits.max_rows:
                self._truncated = True
                return
            converted = tuple(to_json_value(value) for value in row)
            self._size += len(json.dumps(converted)) + len(", ")
            if self._size > self._limits.max_result_chars:
                if not self._rows:
                    raise ConnectorError(
                        f"One row is longer than {self._limits.max_result_chars} characters:"
                        " aggregate it or select fewer columns"
                    )
                self._truncated = True
                return
            self._rows.append(converted)

    def result(self) -> QueryResult:
        return QueryResult(columns=self._columns, rows=tuple(self._rows), truncated=self._truncated)


def to_json_value(value: object) -> JsonValue:
    """Convert a value returned by a driver into a value the harness models accept.

    NaN and infinity become `None`. Integers and decimals stay numbers when no precision is
    lost and they have fewer than `MAX_INTEGER_DIGITS` digits, and become text otherwise.
    Dates and times become ISO strings, durations become seconds, bytes become hexadecimal
    strings, enums become their value, sets become sorted lists, invalid unicode is replaced
    and any other type becomes its text.

    Raises `ConnectorError` for anything that cannot be converted: values nested deeper than
    `MAX_DEPTH`, keys of a mapping that become the same text, iterators, or a value whose
    conversion fails.
    """
    try:
        return _convert(value, 0)
    except ConnectorError:
        raise
    except Exception as error:
        raise ConnectorError(f"Cannot convert a value of type {type(value).__name__}") from error


def _convert(value: object, depth: int) -> JsonValue:
    if depth > MAX_DEPTH:
        raise ConnectorError(f"Value is nested deeper than {MAX_DEPTH} levels")
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, Enum):
        return _convert(value.value, depth + 1)
    if isinstance(value, str):
        return _clean_text(value)
    if isinstance(value, Integral):
        integer = int(value)
        return integer if abs(integer) < 10**MAX_INTEGER_DIGITS else str(integer)
    if isinstance(value, Real):
        number = float(value)
        return number if math.isfinite(number) else None
    if isinstance(value, Decimal):
        return _convert_decimal(value)
    if isinstance(value, date | time):
        return value.isoformat()
    if isinstance(value, timedelta):
        return value.total_seconds()
    if isinstance(value, bytes | bytearray | memoryview):
        return bytes(value).hex()
    if isinstance(value, list | tuple):
        return [_convert(item, depth + 1) for item in value]
    if isinstance(value, set | frozenset):
        return [_convert(item, depth + 1) for item in sorted(value, key=repr)]
    if isinstance(value, Mapping):
        return _convert_mapping(value, depth)
    if isinstance(value, Iterator):
        raise ConnectorError("Iterators cannot be converted, materialize them first")
    return _clean_text(str(value))


def _convert_decimal(value: Decimal) -> JsonValue:
    if not value.is_finite():
        return None
    if value == value.to_integral_value() and value.adjusted() < MAX_INTEGER_DIGITS:
        return int(value)
    number = float(value)
    if math.isfinite(number) and Decimal(repr(number)) == value:
        return number
    return str(value)


def _convert_mapping(value: Mapping[object, object], depth: int) -> JsonValue:
    result: dict[str, JsonValue] = {}
    for key, item in value.items():
        name = _clean_text(key if isinstance(key, str) else str(key))
        if name in result:
            raise ConnectorError(f"Duplicate key after conversion: {name!r}")
        result[name] = _convert(item, depth + 1)
    return result


def _clean_text(value: str) -> str:
    return value.encode("utf-8", "replace").decode("utf-8")
