"""Text of a PDF, page by page, without the characters a reader cannot see.

A character is hidden when it is drawn in an invisible render mode (`3 Tr`, `7 Tr`), when its
font is smaller than `MIN_VISIBLE_SIZE` points, when it is filled in white or nearly white, or
when it lies outside the page. Hidden text is a classic way to slip instructions to a model past
a human reviewer: it is removed from the text and counted per page.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from io import BytesIO

from pdfminer.converter import PDFPageAggregator
from pdfminer.layout import LAParams, LTAnno, LTChar, LTComponent, LTPage, LTTextLine
from pdfminer.pdfcolor import PDFColorSpace
from pdfminer.pdfdevice import PDFTextSeq
from pdfminer.pdfinterp import (
    PDFGraphicState,
    PDFPageInterpreter,
    PDFResourceManager,
    PDFTextState,
)
from pdfminer.pdfpage import PDFPage

from askmydata.errors import AskMyDataError

MIN_VISIBLE_SIZE = 4.0
WHITE_THRESHOLD = 0.95
MAX_PAGES = 200
INVISIBLE_RENDER_MODES = (3, 7)


class PdfError(AskMyDataError):
    """The PDF cannot be read: invalid, protected by a password, or too long."""

    code = "document_unreadable"
    user_message = "A business document could not be read."


@dataclass(frozen=True)
class PdfPage:
    number: int
    text: str
    hidden_chars: int


class _VisibleTextAggregator(PDFPageAggregator):
    """Skips text drawn in an invisible render mode, and counts its bytes."""

    invisible = 0

    def render_string(
        self,
        textstate: PDFTextState,
        seq: PDFTextSeq,
        ncs: PDFColorSpace,
        graphicstate: PDFGraphicState,
    ) -> None:
        if textstate.render in INVISIBLE_RENDER_MODES:
            self.invisible += sum(len(item) for item in seq if isinstance(item, bytes))
            return
        super().render_string(textstate, seq, ncs, graphicstate)


def pdf_pages(data: bytes) -> list[PdfPage]:
    """The visible text of each page, with the number of hidden characters removed."""
    manager = PDFResourceManager()
    device = _VisibleTextAggregator(manager, laparams=LAParams())
    interpreter = PDFPageInterpreter(manager, device)
    pages = []
    try:
        for number, page in enumerate(PDFPage.get_pages(BytesIO(data)), start=1):
            if number > MAX_PAGES:
                raise PdfError(f"more than {MAX_PAGES} pages")
            device.invisible = 0
            interpreter.process_page(page)
            pages.append(_page_text(number, device.get_result(), device.invisible))
    except PdfError:
        raise
    except Exception as error:
        raise PdfError("cannot read the PDF") from error
    return pages


def _page_text(number: int, page: LTPage, invisible: int) -> PdfPage:
    lines = []
    hidden = invisible
    for line in _text_lines(page):
        visible = []
        for item in line:
            if isinstance(item, LTChar):
                if _is_hidden(item, page):
                    hidden += 1
                    continue
                visible.append(item.get_text())
            elif isinstance(item, LTAnno):
                visible.append(item.get_text())
        lines.append("".join(visible).rstrip())
    return PdfPage(number=number, text="\n".join(lines).strip(), hidden_chars=hidden)


def _text_lines(component: LTComponent) -> Iterator[LTTextLine]:
    if isinstance(component, LTTextLine):
        yield component
    elif hasattr(component, "__iter__"):
        for child in component:
            yield from _text_lines(child)


def _is_hidden(char: LTChar, page: LTPage) -> bool:
    return char.size < MIN_VISIBLE_SIZE or _is_white(char) or _outside(char, page)


def _is_white(char: LTChar) -> bool:
    color = char.graphicstate.ncolor
    values = color if isinstance(color, tuple | list) else (color,)
    numbers = [value for value in values if isinstance(value, int | float)]
    if not numbers or len(numbers) != len(values):
        return False
    if len(numbers) == 4:
        return all(value <= 1 - WHITE_THRESHOLD for value in numbers)
    return all(value >= WHITE_THRESHOLD for value in numbers)


def _outside(char: LTChar, page: LTPage) -> bool:
    left, bottom, right, top = page.bbox
    return char.x1 <= left or char.x0 >= right or char.y1 <= bottom or char.y0 >= top
