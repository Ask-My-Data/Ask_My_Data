"""Event log: one JSON Lines file per session, secrets masked before writing.

Format and rules: `docs/traces.md`.
"""

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from pydantic import TypeAdapter, ValidationError

from askmydata.errors import error_code
from askmydata.harness.context import ContextExhaustedError
from askmydata.harness.models import ErrorPayload, Event, EventPayload, RetryPayload
from askmydata.llm import LLMError
from askmydata.private_files import private_dir
from askmydata.redaction import redact, secret_values

DEFAULT_TRACE_DIR = Path("traces")
SESSION_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
MAX_ERROR_MESSAGE = 200

PAYLOAD: TypeAdapter[EventPayload] = TypeAdapter(EventPayload)


class EventLog:
    """Writes the events of every session in `directory`, one `<session_id>.jsonl` file each."""

    def __init__(
        self, directory: Path = DEFAULT_TRACE_DIR, environ: Mapping[str, str] | None = None
    ) -> None:
        self.directory = directory
        self._secrets = secret_values(os.environ if environ is None else environ)

    def record(self, session_id: str, actor: str, payload: EventPayload) -> Event:
        """Append an event and return it as written, with secrets masked."""
        path = self._path(session_id)
        event = Event(session_id=session_id, actor=actor, payload=self._masked(payload))
        private_dir(self.directory)
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW
        descriptor = os.open(path, flags, 0o600)
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "a", encoding="utf-8") as file:
            file.write(event.model_dump_json() + "\n")
        return event

    def load(self, session_id: str) -> list[Event]:
        """Read back the events of a finished or running session, in order."""
        with self._path(session_id).open(encoding="utf-8") as file:
            return [Event.model_validate_json(line) for line in file if line.strip()]

    def _masked(self, payload: EventPayload) -> EventPayload:
        try:
            return PAYLOAD.validate_python(redact(payload.model_dump(mode="json"), self._secrets))
        except ValidationError:
            return ErrorPayload(
                error_type="RedactionError", message="event dropped: masking broke it"
            )

    def _path(self, session_id: str) -> Path:
        if not SESSION_ID.fullmatch(session_id):
            raise ValueError("invalid session id")
        return self.directory / f"{session_id}.jsonl"


def error_payload(error: Exception) -> ErrorPayload:
    """The error's type and code. Only messages written by our own code are kept, shortened:
    those of the LLM adapters and of `ContextExhaustedError` (token counts only).

    Any other exception may quote data or driver messages, so its message is not recorded.
    """
    message = ""
    if isinstance(error, LLMError | ContextExhaustedError):
        try:
            message = str(error)[:MAX_ERROR_MESSAGE]
        except Exception:
            message = ""
    return ErrorPayload(error_type=type(error).__name__, message=message, code=error_code(error))


def retry_payload(
    target: Literal["llm", "tool"],
    attempt: int,
    max_attempts: int,
    error: Exception,
    delay: float,
    tool_name: str | None = None,
) -> RetryPayload:
    """A failed attempt that will run again, its error described as by `error_payload`."""
    described = error_payload(error)
    return RetryPayload(
        target=target,
        tool_name=tool_name,
        attempt=attempt,
        max_attempts=max_attempts,
        error_type=described.error_type,
        code=described.code or "error",
        message=described.message,
        delay_ms=delay * 1000,
    )
