"""Text cleaning shared by every document format.

The text is normalised (NFKC), then the characters a reader cannot see are removed: format
characters (zero-width, bidi controls, tags), controls other than newline and tab, private use
characters, fillers that render as blank, and variation selectors, which can encode hidden text.
"""

import unicodedata

KEPT_CONTROLS = {"\n", "\t"}
REMOVED_CATEGORIES = {"Cc", "Cf", "Co"}
INVISIBLE = {chr(code) for code in (0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x2800, 0x3164, 0xFFA0)}
VARIATION_SELECTORS = ((0xFE00, 0xFE0F), (0xE0100, 0xE01EF))


def clean(text: str) -> tuple[str, int]:
    """`text` in NFKC without invisible and control characters, and how many were removed."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n")
    normalized = unicodedata.normalize("NFKC", lines)
    kept = [char for char in normalized if not _removable(char)]
    return "".join(kept).strip(), len(normalized) - len(kept)


def _removable(char: str) -> bool:
    if char in KEPT_CONTROLS:
        return False
    if char in INVISIBLE or unicodedata.category(char) in REMOVED_CATEGORIES:
        return True
    return any(low <= ord(char) <= high for low, high in VARIATION_SELECTORS)


def invisible_warning(removed: int) -> list[str]:
    if not removed:
        return []
    return [f"{removed} invisible or control characters removed"]
