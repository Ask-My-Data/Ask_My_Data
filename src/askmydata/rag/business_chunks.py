"""Chunks of the business documentation (#45): the passages that are indexed and searched.

A section is one chunk; each row of a Markdown table is its own chunk, with the table header, so
a glossary term has its own definition; a chunk longer than `MAX_CHUNK_CHARS` is split at line
ends. Every chunk keeps its document and location. Rules and reasons: `docs/rag.md`.
"""

import re
from collections.abc import Iterator, Sequence

from askmydata.harness.models import NonEmptyStr, Record
from askmydata.rag.business_docs import BusinessDocument, Section

MAX_CHUNK_CHARS = 1500
"""About 400 tokens: under the 512 tokens e5 reads, with room for the location."""

TABLE_SEPARATOR = re.compile(r"\|?\s*:?-{3,}")
LOCATION_SEPARATOR = " > "


class BusinessChunk(Record):
    """A passage of a business document and where it comes from.

    `term`: what the passage defines, the first cell of a table row, else the last heading of
    the location, else the document title (a PDF page).
    """

    source: NonEmptyStr
    document: NonEmptyStr
    location: NonEmptyStr
    term: NonEmptyStr
    text: NonEmptyStr


def business_chunks(documents: Sequence[BusinessDocument]) -> list[BusinessChunk]:
    """The chunks of `documents`, in document and section order."""
    chunks = []
    for document in documents:
        for section in document.sections:
            default_term = (
                document.title
                if document.format == "pdf"
                else section.location.split(LOCATION_SEPARATOR)[-1]
            )
            for term, text in _passages(section):
                for part in split_text(text):
                    chunks.append(
                        BusinessChunk(
                            source=document.source,
                            document=document.path,
                            location=section.location,
                            term=term or default_term,
                            text=part,
                        )
                    )
    return chunks


def split_text(text: str, limit: int = MAX_CHUNK_CHARS) -> list[str]:
    """`text` in parts of at most `limit` characters, cut at line ends when a line fits."""
    parts: list[str] = []
    current = ""
    for line in text.split("\n"):
        while len(line) > limit:
            if current:
                parts.append(current)
                current = ""
            parts.append(line[:limit])
            line = line[limit:]
        if current and len(current) + 1 + len(line) > limit:
            parts.append(current)
            current = line
        else:
            current = f"{current}\n{line}" if current else line
    parts.append(current)
    return [part.strip() for part in parts if part.strip()]


def _passages(section: Section) -> Iterator[tuple[str | None, str]]:
    """The table rows of `section` (with their first cell) and the rest of its text."""
    lines = section.text.split("\n")
    rest: list[str] = []
    index = 0
    while index < len(lines):
        if _starts_table(lines, index):
            header = lines[index].strip()
            index += 2
            while index < len(lines) and lines[index].strip().startswith("|"):
                row = lines[index].strip()
                yield _first_cell(row), f"{header}\n{row}"
                index += 1
        else:
            rest.append(lines[index])
            index += 1
    text = "\n".join(rest).strip()
    if text:
        yield None, text


def _starts_table(lines: list[str], index: int) -> bool:
    return (
        index + 1 < len(lines)
        and lines[index].strip().startswith("|")
        and TABLE_SEPARATOR.match(lines[index + 1].strip()) is not None
    )


def _first_cell(row: str) -> str | None:
    cells = row.strip("|").split("|")
    return cells[0].strip().strip("*`").strip() or None
