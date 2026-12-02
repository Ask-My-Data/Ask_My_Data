import asyncio

import pytest

from askmydata.agents import Agent, AgentError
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

    async def run(self, request: DiscoveryInput) -> DiscoveryOutput:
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
        return await asyncio.gather(*(discovery.run(DiscoveryInput(question=q)) for q in questions))

    outputs = asyncio.run(run_all())

    assert [output.context.data_source for output in outputs] == ["a", "b", "c"]


def test_agent_failure_raises_agent_error() -> None:
    with pytest.raises(AgentError, match="max_iterations"):
        asyncio.run(discovery.run(DiscoveryInput(question="fail")))
