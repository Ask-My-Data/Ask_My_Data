"""Session lifecycle: create, ask (first question or follow-up), resume, close (see ADR 0002).

Sessions are saved as JSON, either in memory (tests) or in one file per session. The history is
checked on every save and load, so a corrupted session is rejected instead of being sent to a
model. The manager refuses to work on a session that is already in use in this process.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Protocol

from askmydata.errors import AskMyDataError
from askmydata.harness.history import check_history
from askmydata.harness.loop import AgentLoop
from askmydata.harness.models import SessionState
from askmydata.private_files import write_private

SESSION_ID_PATTERN = re.compile(r"s_[0-9a-f]{32}")


class SessionError(AskMyDataError):
    """Base class for session management errors."""

    code = "session_error"
    user_message = "The session could not be used."


class SessionNotFoundError(SessionError):
    code = "session_not_found"
    user_message = "This session does not exist."


class SessionBusyError(SessionError):
    """Another operation is already running on this session."""

    code = "session_busy"
    retryable = True
    user_message = "This session is already answering a question. Wait for it to finish."


class SessionStore(Protocol):
    def save(self, state: SessionState) -> None: ...

    def load(self, session_id: str) -> SessionState:
        """Return the saved session, or raise `SessionNotFoundError`."""
        ...


def _dump(state: SessionState) -> str:
    check_history(state.messages)
    return state.model_dump_json()


def _parse(data: str) -> SessionState:
    state = SessionState.model_validate_json(data)
    check_history(state.messages)
    return state


class InMemorySessionStore:
    """Keeps sessions as JSON, so a loaded session never shares objects with the saved one."""

    def __init__(self) -> None:
        self._sessions: dict[str, str] = {}

    def save(self, state: SessionState) -> None:
        self._sessions[state.id] = _dump(state)

    def load(self, session_id: str) -> SessionState:
        try:
            return _parse(self._sessions[session_id])
        except KeyError:
            raise SessionNotFoundError(session_id) from None


class JsonFileSessionStore:
    """One `<session id>.json` file per session in `directory`, readable by its owner only."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def save(self, state: SessionState) -> None:
        write_private(self._path(state.id), _dump(state))

    def load(self, session_id: str) -> SessionState:
        try:
            data = self._path(session_id).read_text(encoding="utf-8")
        except FileNotFoundError:
            raise SessionNotFoundError(session_id) from None
        return _parse(data)

    def _path(self, session_id: str) -> Path:
        if not SESSION_ID_PATTERN.fullmatch(session_id):
            raise SessionNotFoundError(session_id)
        return self.directory / f"{session_id}.json"


class SessionManager:
    """Runs questions in saved sessions.

    Busy sessions are tracked in this process only: several processes sharing one store need
    a lock in the store itself.
    """

    def __init__(self, store: SessionStore, loop: AgentLoop) -> None:
        self.store = store
        self.loop = loop
        self._busy: set[str] = set()

    def create(self) -> SessionState:
        """A new empty session. The system prompt is not stored: it comes from the agent."""
        state = SessionState()
        self.store.save(state)
        return state

    async def ask(self, session_id: str, question: str) -> SessionState:
        """Start a turn with `question` (first question or follow-up) and run it."""
        async with self._use(session_id):
            state = self.store.load(session_id)
            state.start_turn(question)
            self.store.save(state)
            return await self._run(state)

    async def resume(self, session_id: str) -> SessionState:
        """Run again a turn that was interrupted, for example by a crash, from its start."""
        async with self._use(session_id):
            state = self.store.load(session_id)
            if not state.in_turn:
                raise SessionError(f"session {session_id} has no interrupted turn")
            return await self._run(state)

    async def close(self, session_id: str) -> SessionState:
        async with self._use(session_id):
            state = self.store.load(session_id)
            state.close()
            self.store.save(state)
            return state

    def load(self, session_id: str) -> SessionState:
        return self.store.load(session_id)

    async def _run(self, state: SessionState) -> SessionState:
        try:
            await self.loop.run(state)
        except (Exception, asyncio.CancelledError):
            self.store.save(state)  # the loop has set the "error" or "cancelled" stop reason
            raise
        self.store.save(state)
        return state

    @asynccontextmanager
    async def _use(self, session_id: str) -> AsyncIterator[None]:
        # No `await` between the check and the `add`, so two tasks cannot both pass the check.
        if session_id in self._busy:
            raise SessionBusyError(session_id)
        self._busy.add(session_id)
        try:
            yield
        finally:
            self._busy.discard(session_id)
