"""Base types shared by every harness model."""

from datetime import UTC, datetime
from typing import Annotated
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

NonEmptyStr = Annotated[str, Field(min_length=1)]


def utc_now() -> datetime:
    return datetime.now(UTC)


def new_session_id() -> str:
    """A new unique session id, `s_` followed by 32 hex digits."""
    return f"s_{uuid4().hex}"


class Record(BaseModel):
    """Base for everything written to the history or the trace.

    Fields cannot be reassigned, but `frozen` is shallow: nested dicts and lists (tool
    arguments, outputs) can still be modified in place, so treat them as read-only.
    NaN and infinity are rejected because JSON cannot represent them.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
