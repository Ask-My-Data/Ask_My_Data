from askmydata.rag import BusinessDocument, Section
from askmydata.rag.business_chunks import BusinessChunk, business_chunks, split_text

GLOSSARY = """- **Owner:** HR Analytics

| Term | Meaning |
|---|---|
| **Leaver** | An employee whose employment ends in the period. |
| `part_time` | A reduced schedule. |
|  | No term in this row. |

Terms are in English."""


def markdown(*sections: Section) -> BusinessDocument:
    return BusinessDocument(
        source="hr",
        path="hr/glossary.md",
        format="markdown",
        title="HR glossary",
        sections=sections,
    )


def test_each_table_row_is_a_chunk_with_the_header_and_its_first_cell_as_term() -> None:
    chunks = business_chunks([markdown(Section(location="HR glossary", text=GLOSSARY))])

    assert chunks == [
        BusinessChunk(
            source="hr",
            document="hr/glossary.md",
            location="HR glossary",
            term="Leaver",
            text=(
                "| Term | Meaning |\n"
                "| **Leaver** | An employee whose employment ends in the period. |"
            ),
        ),
        BusinessChunk(
            source="hr",
            document="hr/glossary.md",
            location="HR glossary",
            term="part_time",
            text="| Term | Meaning |\n| `part_time` | A reduced schedule. |",
        ),
        BusinessChunk(
            source="hr",
            document="hr/glossary.md",
            location="HR glossary",
            term="HR glossary",
            text="| Term | Meaning |\n|  | No term in this row. |",
        ),
        BusinessChunk(
            source="hr",
            document="hr/glossary.md",
            location="HR glossary",
            term="HR glossary",
            text="- **Owner:** HR Analytics\n\n\nTerms are in English.",
        ),
    ]


def test_a_section_is_one_chunk_named_after_its_last_heading() -> None:
    section = Section(
        location="HR KPI definitions > Indicators > Turnover rate",
        text="Leavers divided by the average headcount.",
    )

    [chunk] = business_chunks([markdown(section)])

    assert chunk.term == "Turnover rate"
    assert chunk.location == "HR KPI definitions > Indicators > Turnover rate"
    assert chunk.text == "Leavers divided by the average headcount."


def test_a_line_starting_with_a_bar_without_separator_is_text() -> None:
    section = Section(location="Notes", text="| not a table |\nplain text")

    [chunk] = business_chunks([markdown(section)])

    assert chunk.text == "| not a table |\nplain text"


def test_a_pdf_page_is_named_after_the_document_title() -> None:
    document = BusinessDocument(
        source="ecommerce",
        path="ecommerce/glossary.pdf",
        format="pdf",
        title="glossary",
        sections=(Section(location="page 2", text="Order: a purchase."),),
    )

    [chunk] = business_chunks([document])

    assert (chunk.document, chunk.location, chunk.term) == (
        "ecommerce/glossary.pdf",
        "page 2",
        "glossary",
    )


def test_a_long_section_is_split_at_line_ends_and_keeps_its_location() -> None:
    lines = [f"line {i:04d} " + "x" * 90 for i in range(40)]
    section = Section(location="Guide > Rules", text="\n".join(lines))

    chunks = business_chunks([markdown(section)])

    assert [len(c.text) for c in chunks] == [1413, 1413, 1211]
    assert {c.location for c in chunks} == {"Guide > Rules"}
    assert "\n".join(c.text for c in chunks) == section.text


def test_a_line_longer_than_the_limit_is_cut() -> None:
    assert split_text("ab\n" + "c" * 25 + "\nd", limit=10) == [
        "ab",
        "cccccccccc",
        "cccccccccc",
        "ccccc\nd",
    ]
