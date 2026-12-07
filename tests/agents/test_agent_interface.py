import asyncio

import pytest

from askmydata.agents import Agent, AgentError, RunContext
from askmydata.agents.contracts import (
    DataContext,
    DiscoveryInput,
    DiscoveryOutput,
    ValidatorInput,
    ValidatorOutput,
)


class FakeDiscovery:
    @property
    def name(self) -> str:
        return "discovery"

    async def run(self, request: DiscoveryInput, context: RunContext) -> DiscoveryOutput:
        await asyncio.sleep(0)  # lets the other requests start
        if request.question == "fail":
            raise AgentError("max_iterations")
        return DiscoveryOutput(context=DataContext(data_source=request.question))


# Both assignments are checked by mypy, which also reports the `type: ignore` if it is unused.
discovery: Agent[DiscoveryInput, DiscoveryOutput] = FakeDiscovery()
wrong: Agent[ValidatorInput, ValidatorOutput] = FakeDiscovery()  # type: ignore[assignment]


def test_agent_handles_several_requests_at_once() -> None:
    async def run_all() -> list[DiscoveryOutput]:
        questions = ("a", "b", "c")
        return await asyncio.gather(
            *(discovery.run(DiscoveryInput(question=q), RunContext()) for q in questions)
        )

    outputs = asyncio.run(run_all())

    assert [output.context.data_source for output in outputs] == ["a", "b", "c"]


def test_agent_failure_raises_agent_error() -> None:
    with pytest.raises(AgentError, match="max_iterations"):
        asyncio.run(discovery.run(DiscoveryInput(question="fail"), RunContext()))


def test_a_child_context_is_one_level_deeper_with_its_own_session() -> None:
    root = RunContext()

    child = root.child()
    grandchild = child.child()

    assert (root.parent_session_id, root.depth) == (None, 0)
    assert (child.parent_session_id, child.depth) == (root.session_id, 1)
    assert (grandchild.parent_session_id, grandchild.depth) == (child.session_id, 2)
    assert len({root.session_id, child.session_id, grandchild.session_id}) == 3


def test_an_agent_session_is_linked_to_its_parent() -> None:
    context = RunContext().child()

    state = context.new_session()

    assert (state.id, state.parent_session_id) == (context.session_id, context.parent_session_id)
