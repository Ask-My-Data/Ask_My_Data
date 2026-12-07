import math
from collections.abc import Iterator, Mapping, Sequence
from datetime import date, time, timedelta
from decimal import Decimal
from enum import Enum
from numbers import Integral, Real

from pydantic import JsonValue

from askmydata.connectors.base import ConnectorError, QueryResult

MAX_DEPTH = 100
MAX_INTEGER_DIGITS = 100


def query_result(
    columns: Sequence[str], rows: Sequence[Sequence[object]], max_rows: int
) -> QueryResult:
    """Build the result of rows fetched with `fetchmany(max_rows + 1)`: an extra row means more."""
    return QueryResult(
        columns=tuple(columns),
        rows=tuple(tuple(to_json_value(value) for value in row) for row in rows[:max_rows]),
        truncated=len(rows) > max_rows,
    )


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
