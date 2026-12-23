from askmydata.rag.business_index import document_changes

KPI = ("hr/kpi.md", "KPI > Turnover rate", "Turnover rate", "Leavers divided by headcount.")
HIRES = ("hr/kpi.md", "KPI > Hires", "Hires", "Employees hired in the period.")
LEAVER = ("hr/glossary.md", "Glossary", "Leaver", "| Leaver | An employee who left. |")
NOTE = ("hr/note.md", "Note", "Note", "Headcount is counted at month end.")


def test_documents_are_added_changed_or_removed() -> None:
    edited = (*HIRES[:3], "Employees whose hire date falls in the period.")

    changes = document_changes([KPI, HIRES, LEAVER], [KPI, edited, NOTE])

    assert changes == (("hr/note.md",), ("hr/kpi.md",), ("hr/glossary.md",))


def test_the_order_of_the_passages_is_not_a_change() -> None:
    assert document_changes([KPI, HIRES, LEAVER], [LEAVER, HIRES, KPI]) == ((), (), ())


def test_a_passage_found_once_more_is_a_change() -> None:
    assert document_changes([KPI, HIRES], [KPI, HIRES, HIRES]) == ((), ("hr/kpi.md",), ())


def test_a_moved_passage_is_a_change() -> None:
    moved = ("hr/kpi.md", "KPI > Rates > Turnover rate", *KPI[2:])

    assert document_changes([KPI, HIRES], [moved, HIRES]) == ((), ("hr/kpi.md",), ())


def test_each_list_is_sorted() -> None:
    documents = [(f"hr/{name}.md", "Section", "Term", "Text") for name in ("c", "a", "b")]

    assert document_changes([], documents) == (("hr/a.md", "hr/b.md", "hr/c.md"), (), ())
    assert document_changes(documents, []) == ((), (), ("hr/a.md", "hr/b.md", "hr/c.md"))
