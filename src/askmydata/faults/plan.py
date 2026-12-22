"""Which faults to inject, from a configuration or the `ASKMYDATA_FAULTS` flag (#25).

A flag holds faults separated by commas, each written `kind[@target][:times]`:

- `llm_timeout`: every model call of the wrapped adapter times out;
- `tool_unavailable@ecommerce:1`: the first call to the `ecommerce` source fails, then it works;
- `agent_failure@sql_analyst:2`: the first two runs of the SQL Analyst fail.

Kinds and targets: `docs/fault-injection.md`.
"""

import os
from collections.abc import Mapping
from typing import Literal, get_args

from pydantic import PositiveInt, ValidationError

from askmydata.harness.models import NonEmptyStr, Record

ENV_VAR = "ASKMYDATA_FAULTS"
"""The environment variable read by `FaultPlan.from_env`."""

FaultKind = Literal["llm_timeout", "sql_error", "tool_unavailable", "agent_failure"]

FAULT_KINDS: tuple[str, ...] = get_args(FaultKind)


class Fault(Record):
    """One fault to inject.

    `target` is the name given to a wrapper (an agent, a data source or the owner of a model
    adapter); `None` matches every target. The first `times` matching calls fail, then calls
    work again; `None` makes every matching call fail.
    """

    kind: FaultKind
    target: NonEmptyStr | None = None
    times: PositiveInt | None = None


class FaultPlan(Record):
    """The faults of a run. Empty by default: nothing is injected."""

    faults: tuple[Fault, ...] = ()

    @classmethod
    def parse(cls, spec: str) -> "FaultPlan":
        """The plan written in `spec` (`kind[@target][:times]`, separated by commas).

        Raises `ValueError` on an unknown kind or a malformed item.
        """
        items = [item.strip() for item in spec.split(",")]
        return cls(faults=tuple(_parse_item(item) for item in items if item))

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "FaultPlan":
        """The plan of the `ASKMYDATA_FAULTS` variable, empty when it is not set."""
        environ = os.environ if environ is None else environ
        return cls.parse(environ.get(ENV_VAR, ""))


def _parse_item(item: str) -> Fault:
    head, _, times = item.partition(":")
    kind, has_target, target = head.partition("@")
    kind = kind.strip()
    if kind not in FAULT_KINDS:
        raise ValueError(f"Unknown fault kind {kind!r} in {item!r}: use one of {FAULT_KINDS}")
    if has_target and not target.strip():
        raise ValueError(f"Missing target after '@' in {item!r}")
    if times and not times.strip().isdigit():
        raise ValueError(f"The number of failing calls must be a positive integer in {item!r}")
    try:
        return Fault.model_validate(
            {
                "kind": kind,
                "target": target.strip() or None,
                "times": int(times) if times else None,
            }
        )
    except ValidationError as error:
        raise ValueError(f"Invalid fault {item!r}: {error.errors()[0]['msg']}") from None
