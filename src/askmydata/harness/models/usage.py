"""Token usage and the reasons a run stops."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from askmydata.harness.models.base import Record


class TokenUsage(Record):
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def __add__(self, other: TokenUsage) -> TokenUsage:
        return TokenUsage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
        )


StopReason = Literal[
    "final_answer",
    "max_iterations",
    "call_budget_exhausted",
    "context_exhausted",
    "error",
    "cancelled",
]
