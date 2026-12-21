"""Markdown split by headings: each section is located by the path of the headings above it.

Headings inside fenced code blocks are text. `Indicators > Turnover rate` locates the text under
`### Turnover rate`, itself under `## Indicators`.
"""

import re

HEADING = re.compile(r"(#{1,6})\s+(.+?)\s*#*\s*$")
FENCE = re.compile(r"\s*(```|~~~)")


def markdown_title(text: str) -> str | None:
    """The first level-1 heading."""
    for line in text.split("\n"):
        heading = HEADING.match(line)
        if heading and heading.group(1) == "#":
            return heading.group(2)
    return None


def markdown_sections(text: str, default: str) -> list[tuple[str, str]]:
    """One section per heading, located by the path of headings above it."""
    sections: list[tuple[str, str]] = []
    headings: list[str] = []
    body: list[str] = []
    in_code = False

    def close() -> None:
        content = "\n".join(body).strip()
        if content:
            location = " > ".join(headings) or default
            sections.append((location, content))
        body.clear()

    for line in text.split("\n"):
        if FENCE.match(line):
            in_code = not in_code
        heading = None if in_code else HEADING.match(line)
        if heading:
            close()
            level = len(heading.group(1))
            headings[level - 1 :] = [heading.group(2)]
        else:
            body.append(line)
    close()
    return sections
