import asyncio
import stat
from collections.abc import Sequence
from pathlib import Path

import pytest

from askmydata.harness.history import InvalidHistoryError
from askmydata.harness.loop import AgentLoop
from askmydata.harness.models import (
    AssistantMessage,
    Message,
    ProviderData,
    SessionState,
    SessionStateError,
    SystemMessage,
    TokenUsage,
    ToolSpec,
    UserMessage,
)
from askmydata.harness.sessions import (
    InMemorySessionStore,
    JsonFileSessionStore,
    SessionBusyError,
    SessionError,
    SessionManager,
    SessionNotFoundError,
    SessionStore,
)
from askmydata.harness.tools import ToolRegistry
from askmydata.harness.trace import EventLog
from askmydata.llm import LLMAdapter, LLMError, LLMResponse
from askmydata.llm.mock import MockAdapter

PROMPT = "You answer questions about data."


def reply(content: str) -> LLMResponse:
    message = AssistantMessage(content=content)
    return LLMResponse(message=message, usage=TokenUsage(input_tokens=10), model="mock")


@pytest.fixture(autouse=True)
def in_tmp_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Traces are written to the working directory: keep them out of the repository."""
    monkeypatch.chdir(tmp_path)


def new_loop(model: LLMAdapter) -> AgentLoop:
    return AgentLoop("agent", model, ToolRegistry(), EventLog(environ={}), system_prompt=PROMPT)


def manager(*answers: str, store: SessionStore | None = None) -> SessionManager:
    model = MockAdapter([reply(a) for a in answers])
    return SessionManager(store or InMemorySessionStore(), new_loop(model))


def model_calls(sessions: SessionManager) -> list[list[Message]]:
    model = sessions.loop.llm
    assert isinstance(model, MockAdapter)
    return [messages for messages, _ in model.calls]


class BlockingModel:
    """A model that waits until `release` is set, to keep a session busy."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def complete(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec] = (),
        max_output_tokens: int | None = None,
    ) -> LLMResponse:
        self.started.set()
        await self.release.wait()
        return reply("done")


# --- Lifecycle ---


def test_create_saves_a_new_session() -> None:
    sessions = manager()

    state = sessions.create()

    assert sessions.load(state.id) == state
    assert state.messages == []
    assert (state.status, state.turn, state.stop_reason) == ("active", 0, None)


def test_ask_runs_a_turn_and_saves_it() -> None:
    sessions = manager("1532 orders.")
    session_id = sessions.create().id

    state = asyncio.run(sessions.ask(session_id, "How many orders?"))

    assert state.stop_reason == "final_answer"
    assert [m.role for m in state.messages] == ["user", "assistant"]
    assert sessions.load(session_id) == state


def test_follow_up_continues_the_same_session() -> None:
    sessions = manager("1532 orders.", "120 in May.")
    session_id = sessions.create().id

    asyncio.run(sessions.ask(session_id, "How many orders?"))
    state = asyncio.run(sessions.ask(session_id, "And in May?"))

    assert (state.id, state.turn, state.stop_reason) == (session_id, 2, "final_answer")
    assert (state.iterations, state.llm_calls) == (1, 2)
    assert state.usage == TokenUsage(input_tokens=20)
    # The model sees the agent's prompt and the first turn when answering the follow-up.
    assert [m.role for m in model_calls(sessions)[1]] == ["system", "user", "assistant", "user"]


def test_system_prompt_comes_from_the_agent_and_is_not_stored() -> None:
    sessions = manager("1532 orders.", "120 in May.")
    session_id = sessions.create().id

    asyncio.run(sessions.ask(session_id, "How many orders?"))
    sessions.loop.system_prompt = "New prompt."
    asyncio.run(sessions.ask(session_id, "And in May?"))

    first_call, follow_up = model_calls(sessions)
    assert first_call[0] == SystemMessage(content=PROMPT)
    assert follow_up[0] == SystemMessage(content="New prompt.")  # a prompt change applies at once
    assert not any(isinstance(m, SystemMessage) for m in sessions.load(session_id).messages)


def test_closed_session_is_saved_and_refuses_questions() -> None:
    sessions = manager("1532 orders.")
    session_id = sessions.create().id

    assert asyncio.run(sessions.close(session_id)).status == "closed"
    assert sessions.load(session_id).status == "closed"
    with pytest.raises(SessionStateError, match="closed"):
        asyncio.run(sessions.ask(session_id, "How many orders?"))
    assert model_calls(sessions) == []


def test_unknown_session_is_not_found() -> None:
    with pytest.raises(SessionNotFoundError):
        asyncio.run(manager().ask("s_" + "0" * 32, "How many orders?"))


# --- Errors and resume ---


def test_failed_turn_is_saved_and_allows_a_follow_up() -> None:
    sessions = manager()  # no scripted answer: the model call fails
    session_id = sessions.create().id

    with pytest.raises(LLMError):
        asyncio.run(sessions.ask(session_id, "How many orders?"))

    assert sessions.load(session_id).stop_reason == "error"
    sessions.loop.llm = MockAdapter([reply("1532 orders.")])
    state = asyncio.run(sessions.ask(session_id, "How many orders?"))
    assert (state.turn, state.stop_reason) == (2, "final_answer")


def test_interrupted_turn_can_be_resumed() -> None:
    # The process died during a turn: the store holds the state saved when it started.
    store = InMemorySessionStore()
    state = SessionState()
    state.start_turn("How many orders?")
    store.save(state)
    sessions = manager("1532 orders.", store=store)

    with pytest.raises(SessionStateError, match="has not finished"):
        asyncio.run(sessions.ask(state.id, "Another question?"))
    resumed = asyncio.run(sessions.resume(state.id))

    assert (resumed.turn, resumed.stop_reason) == (1, "final_answer")
    assert [m.role for m in resumed.messages] == ["user", "assistant"]


def test_resume_needs_an_interrupted_turn() -> None:
    sessions = manager()
    session_id = sessions.create().id

    with pytest.raises(SessionError, match="no interrupted turn"):
        asyncio.run(sessions.resume(session_id))


# --- Concurrency ---


def test_busy_session_refuses_other_operations() -> None:
    model = BlockingModel()
    sessions = SessionManager(InMemorySessionStore(), new_loop(model))
    session_id = sessions.create().id
    other_id = sessions.create().id

    async def scenario() -> None:
        running = asyncio.create_task(sessions.ask(session_id, "How many orders?"))
        await model.started.wait()

        with pytest.raises(SessionBusyError):
            await sessions.ask(session_id, "And in May?")
        with pytest.raises(SessionBusyError):
            await sessions.close(session_id)
        assert (await sessions.close(other_id)).status == "closed"  # other sessions still work

        model.release.set()
        assert (await running).stop_reason == "final_answer"
        assert (await sessions.close(session_id)).status == "closed"  # free again

    asyncio.run(scenario())


def test_a_cancelled_turn_is_saved_as_finished() -> None:
    model = BlockingModel()
    sessions = SessionManager(InMemorySessionStore(), new_loop(model))
    session_id = sessions.create().id

    async def scenario() -> None:
        running = asyncio.create_task(sessions.ask(session_id, "How many orders?"))
        await model.started.wait()
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running

    asyncio.run(scenario())

    saved = sessions.load(session_id)
    assert (saved.turn, saved.stop_reason, saved.in_turn) == (1, "cancelled", False)
    with pytest.raises(SessionError, match="no interrupted turn"):
        asyncio.run(sessions.resume(session_id))


# --- Stores ---


def stored_session() -> SessionState:
    signature = ProviderData(provider="gemini", data={"signature": "abc"})
    state = SessionState()
    state.start_turn("How many orders?")
    state.messages.append(AssistantMessage(content="1532 orders.", provider_data=signature))
    state.finish("final_answer")
    return state


@pytest.fixture(params=["memory", "files"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> SessionStore:
    if request.param == "memory":
        return InMemorySessionStore()
    return JsonFileSessionStore(tmp_path / "sessions")


def test_store_round_trip_keeps_everything(store: SessionStore) -> None:
    state = stored_session()

    store.save(state)
    loaded = store.load(state.id)

    assert loaded == state
    assert loaded is not state
    loaded.messages.append(UserMessage(content="not saved"))
    assert store.load(state.id) == state


def test_store_refuses_to_save_an_invalid_history(store: SessionStore) -> None:
    state = SessionState(messages=[SystemMessage(content=PROMPT), UserMessage(content="Hi")])

    with pytest.raises(InvalidHistoryError):
        store.save(state)
    with pytest.raises(SessionNotFoundError):
        store.load(state.id)


def test_file_store_rejects_a_corrupted_history(tmp_path: Path) -> None:
    store = JsonFileSessionStore(tmp_path)
    state = stored_session()
    store.save(state)
    path = tmp_path / f"{state.id}.json"
    corrupted = state.model_copy(update={"messages": [*state.messages, SystemMessage(content="x")]})
    path.write_text(corrupted.model_dump_json(), encoding="utf-8")

    with pytest.raises(InvalidHistoryError):
        store.load(state.id)


def test_file_store_writes_one_owner_only_file_per_session(tmp_path: Path) -> None:
    store = JsonFileSessionStore(tmp_path / "sessions")
    state = stored_session()

    store.save(state)
    store.save(state)

    files = list(store.directory.iterdir())
    assert [p.name for p in files] == [f"{state.id}.json"]
    assert stat.S_IMODE(store.directory.stat().st_mode) == 0o700
    assert stat.S_IMODE(files[0].stat().st_mode) == 0o600


@pytest.mark.parametrize("session_id", ["../secret", "s_123", "s_" + "0" * 32 + ".json", ""])
def test_file_store_rejects_ids_that_are_not_session_ids(tmp_path: Path, session_id: str) -> None:
    with pytest.raises(SessionNotFoundError):
        JsonFileSessionStore(tmp_path).load(session_id)
