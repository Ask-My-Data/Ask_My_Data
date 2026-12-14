"""Answer synthesis (#15): the final answer of a question, built from the outputs of a plan run.

Modules:

- `answer`: the `Answer` model and its verification status;
- `facts`: results and sources, collected by code from the step outputs;
- `request`: what the synthesis model sees;
- `synthesizer`: `Synthesizer`, which writes the text and records the answer.
"""

from askmydata.agents.supervisor.synthesis.answer import (
    Answer,
    AnswerResult,
    AnswerSources,
    Verification,
)
from askmydata.agents.supervisor.synthesis.facts import SynthesisError
from askmydata.agents.supervisor.synthesis.synthesizer import InvalidAnswerError, Synthesizer

__all__ = [
    "Answer",
    "AnswerResult",
    "AnswerSources",
    "InvalidAnswerError",
    "SynthesisError",
    "Synthesizer",
    "Verification",
]
