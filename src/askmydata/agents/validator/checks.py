"""Deterministic checks of a SQL result, run by code before the model is asked (#20, ADR 0011).

Each check returns a `Finding`. An `invalid` finding rejects the result without a model call; an
`uncertain` finding caps the final verdict at `uncertain`, whatever the model says. Findings are
also shown to the model, so its reasons can build on them.
"""

from collections.abc import Callable
from typing import Literal

from askmydata.agents.contracts import ValidatorInput
from askmydata.harness.models import NonEmptyStr, Record
from askmydata.sql import SQLValidationError, validate_query

Severity = Literal["invalid", "uncertain"]


class Finding(Record):
    """A problem found by code. `check` names the check, for the trace and the tests."""

    check: NonEmptyStr
    severity: Severity
    reason: NonEmptyStr


def run_checks(request: ValidatorInput, dialect: str) -> tuple[Finding, ...]:
    """Every finding about the result of `request`, in a fixed order."""
    findings = (check(request, dialect) for check in CHECKS)
    return tuple(finding for finding in findings if finding is not None)


def check_tables(request: ValidatorInput, dialect: str) -> Finding | None:
    """The query must be one read query over the tables found by discovery.

    The schema given to the SQL Analyst is the one the result is checked against: a query over
    another table cannot be judged against it. Same parser and rules as before execution.
    """
    allowed = [table.name for table in request.context.tables]
    try:
        validate_query(request.query.sql, dialect, allowed)
    except SQLValidationError as error:
        reason = f"The query is not a read query over the discovered tables: {error}."
        return Finding(check="tables", severity="invalid", reason=reason)
    return None


def check_no_table(request: ValidatorInput, dialect: str) -> Finding | None:
    """The result must come from the data: a query that reads no table (`SELECT 123456`, a CTE
    or `VALUES` of literals) returns values written in the query, for example after a prompt
    injection.

    The query passes `validate_query` with no allowed table only when it reads no real table
    (CTE references are allowed by the same rules). A query refused here reads a table, which
    `check_tables` has already judged.
    """
    try:
        validate_query(request.query.sql, dialect, ())
    except SQLValidationError:
        return None
    reason = "The query reads no table: its result does not come from the data."
    return Finding(check="no_table", severity="invalid", reason=reason)


def check_empty(request: ValidatorInput, dialect: str) -> Finding | None:
    """No rows is a valid result (contracts rule 5), but nothing in it can confirm the analysis."""
    if request.query.result.rows:
        return None
    reason = "The query returned no rows, so the result cannot confirm the analysis."
    return Finding(check="empty", severity="uncertain", reason=reason)


def check_all_null(request: ValidatorInput, dialect: str) -> Finding | None:
    """Only NULL values: typically an aggregate over no rows (`SUM` of nothing is NULL)."""
    rows = request.query.result.rows
    if not rows or any(value is not None for row in rows for value in row):
        return None
    reason = "Every value of the result is NULL: the filters probably matched no rows."
    return Finding(check="all_null", severity="uncertain", reason=reason)


def check_truncated(request: ValidatorInput, dialect: str) -> Finding | None:
    """Rows cut by a limit of the source (`max_rows` or `max_result_chars`, see
    `docs/connectors.md`): the analysis may describe only part of them."""
    result = request.query.result
    if not result.truncated:
        return None
    reason = (
        f"The result was cut after {len(result.rows)} rows by a limit of the source "
        "(rows or size), so the analysis may not cover every row."
    )
    return Finding(check="truncated", severity="uncertain", reason=reason)


CHECKS: tuple[Callable[[ValidatorInput, str], Finding | None], ...] = (
    check_tables,
    check_no_table,
    check_empty,
    check_all_null,
    check_truncated,
)
