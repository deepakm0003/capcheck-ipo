"""Text clean-up applied to every extracted string before matching."""

from __future__ import annotations

import re
import unicodedata

# Glyphs some RHP fonts map badly. U+FFFD appears where an en/em dash or a curly quote has
# no Unicode mapping in the font; in headings it is almost always a dash.
_REPLACEMENTS = {
    "–": "-", "—": "-", "−": "-", "‐": "-", "‑": "-",
    "‘": "'", "’": "'", "“": '"', "”": '"',
    " ": " ", " ": " ", " ": " ",
}
# Zero-width and bidi control characters: invisible to a reader, can hide instructions.
_INVISIBLE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")


_RUPEE_BACKTICK = re.compile(r"`(?=\s?(?:\d|\[|in\b|million\b|crore\b|lakh\b))")


def clean(text: str) -> str:
    # NFC, not NFKC: NFKC turns superscript footnote marks into digits (852.18¹ -> 852.181).
    text = unicodedata.normalize("NFC", text)
    text = _INVISIBLE.sub("", text)
    for bad, good in _REPLACEMENTS.items():
        text = text.replace(bad, good)
    # Rupee fonts used in Indian filings often map the ₹ glyph to a backtick: "`665.00".
    return _RUPEE_BACKTICK.sub("₹", text)


def heading_key(text: str) -> str:
    """Comparable form of a heading: upper case, letters and digits only."""
    text = clean(text).replace("�", " ")
    return re.sub(r"[^A-Z0-9]+", " ", text.upper()).strip()
