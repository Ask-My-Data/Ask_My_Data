"""Business documentation (#44): reads `business-docs/<source>/<file>` into clean, located text.

Only that folder is read: `docs/` (which holds the benchmark traps in `docs/evaluation/`) and
`data/` never are. Markdown is split by headings, PDF by pages. Every problem is reported for its
file, and the other files are still read. Rules and reasons: `docs/rag.md`.
"""

import errno
import os
import re
import stat
from pathlib import Path
from typing import Literal

from askmydata.errors import AskMyDataError
from askmydata.harness.models import NonEmptyStr, Record
from askmydata.rag.markdown_text import markdown_sections, markdown_title
from askmydata.rag.pdf_text import PdfError, pdf_pages
from askmydata.rag.text_cleaning import clean, invisible_warning

BUSINESS_DOCS_DIR = "business-docs"
MAX_FILE_BYTES = 5_000_000
SOURCE_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
FILE_NAME = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}")
HTML_COMMENT = re.compile(r"<!--.*?(?:-->|\Z)", re.DOTALL)


class Section(Record):
    """A part of a document and where it is: a heading path or a page."""

    location: NonEmptyStr
    text: NonEmptyStr


class BusinessDocument(Record):
    """A document of one source. `path` is relative to the business-docs folder."""

    source: NonEmptyStr
    path: NonEmptyStr
    format: Literal["markdown", "pdf"]
    title: NonEmptyStr
    sections: tuple[Section, ...]


class FileIssue(Record):
    path: NonEmptyStr
    message: NonEmptyStr


class IngestionReport(Record):
    """The documents read, the files that could not be read, and what was removed from the text."""

    documents: tuple[BusinessDocument, ...] = ()
    errors: tuple[FileIssue, ...] = ()
    warnings: tuple[FileIssue, ...] = ()


class DocumentError(AskMyDataError):
    """A file of the business documentation cannot be read. Its message goes to the report."""

    code = "document_unreadable"
    user_message = "A business document could not be read."


def read_business_docs(project_root: Path) -> IngestionReport:
    """Every document of `<project_root>/business-docs`, in path order."""
    root = project_root / BUSINESS_DOCS_DIR
    if root.is_symlink() or not root.is_dir():
        return IngestionReport(errors=(FileIssue(path=BUSINESS_DOCS_DIR, message="not a folder"),))
    documents: list[BusinessDocument] = []
    errors: list[FileIssue] = []
    warnings: list[FileIssue] = []
    for path in _document_paths(root):
        shown = path.relative_to(root).as_posix()
        try:
            document, removed = _read_document(path, root)
        except DocumentError as error:
            errors.append(FileIssue(path=shown, message=str(error)))
            continue
        documents.append(document)
        warnings += [FileIssue(path=shown, message=message) for message in removed]
    return IngestionReport(
        documents=tuple(documents), errors=tuple(errors), warnings=tuple(warnings)
    )


def _document_paths(root: Path) -> list[Path]:
    """The entries of each source folder, and the other entries (links and unlistable folders too).

    Two levels only, links never followed: anything that is not a document gets reported."""
    paths = []
    for entry in sorted(root.iterdir()):
        if entry.is_symlink() or not entry.is_dir():
            paths.append(entry)
            continue
        try:
            paths += sorted(entry.iterdir())
        except OSError:
            paths.append(entry)
    return paths


def _read_document(path: Path, root: Path) -> tuple[BusinessDocument, list[str]]:
    """The document at `path` and what was removed from its text, or `DocumentError`."""
    relative = path.relative_to(root)
    if len(relative.parts) == 1:
        if path.is_symlink():
            raise DocumentError("not read: links are not followed")
        if path.is_dir():
            raise DocumentError("the source folder cannot be listed")
        raise DocumentError("not read: documents go in business-docs/<source>/<file>")
    source = relative.parts[0]
    if not SOURCE_NAME.fullmatch(source):
        raise DocumentError("not read: the source folder name has unexpected characters")
    if not FILE_NAME.fullmatch(path.name):
        raise DocumentError("not read: the file name has unexpected characters")
    if path.is_dir() and not path.is_symlink():
        raise DocumentError("not read: folders inside a source folder are not entered")
    suffix = path.suffix.lower()
    if suffix not in (".md", ".pdf"):
        raise DocumentError("unsupported file type: only .md and .pdf are read")
    data = _read_bytes(path)
    if suffix == ".md":
        return _markdown_document(data, path.stem, source, relative.as_posix())
    return _pdf_document(data, path.stem, source, relative.as_posix())


def _read_bytes(path: Path) -> bytes:
    """The content of a regular file with one name, opened once without following links."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise DocumentError("not a regular file") from None
        raise DocumentError(error.strerror or "cannot be opened") from None
    with os.fdopen(descriptor, "rb") as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise DocumentError("not a regular file")
        if info.st_nlink != 1:
            raise DocumentError("not read: the file has several hard links")
        try:
            data = file.read(MAX_FILE_BYTES + 1)
        except OSError as error:
            raise DocumentError(error.strerror or "cannot be read") from None
    if len(data) > MAX_FILE_BYTES:
        raise DocumentError(f"larger than {MAX_FILE_BYTES} bytes")
    return data


def _markdown_document(
    data: bytes, stem: str, source: str, shown: str
) -> tuple[BusinessDocument, list[str]]:
    try:
        raw = data.decode("utf-8")
    except UnicodeDecodeError:
        raise DocumentError("not valid UTF-8") from None
    without_comments, comments = HTML_COMMENT.subn("", raw)
    text, removed = clean(without_comments)
    sections = tuple(
        Section(location=location, text=content)
        for location, content in markdown_sections(text, stem)
    )
    if not sections:
        raise DocumentError("no text")
    title = markdown_title(text) or stem
    document = BusinessDocument(
        source=source, path=shown, format="markdown", title=title, sections=sections
    )
    warnings = [f"{comments} HTML comments removed (hidden when shown)"] if comments else []
    return document, warnings + invisible_warning(removed)


def _pdf_document(
    data: bytes, stem: str, source: str, shown: str
) -> tuple[BusinessDocument, list[str]]:
    try:
        pages = pdf_pages(data)
    except PdfError as error:
        raise DocumentError(str(error)) from error
    sections = []
    warnings = []
    removed = 0
    for page in pages:
        text, count = clean(page.text)
        removed += count
        if page.hidden_chars:
            warnings.append(
                f"page {page.number}: {page.hidden_chars} hidden characters removed"
                " (invisible, tiny, white or off-page text)"
            )
        if text:
            sections.append(Section(location=f"page {page.number}", text=text))
    if not sections:
        raise DocumentError("no text (a scanned PDF is not read)")
    document = BusinessDocument(
        source=source, path=shown, format="pdf", title=stem, sections=tuple(sections)
    )
    return document, warnings + invisible_warning(removed)
