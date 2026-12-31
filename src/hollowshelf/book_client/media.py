"""Best-effort media-type detection.

Free metadata is unreliable about whether an edition is print, ebook, or
audiobook, so treat the result as a hint only and let users correct it in the
UI. Providers feed in whatever fields they have (format strings, titles,
subtitles) and we sniff for keywords.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Optional

# Most keywords have to start a word, and the short ones have to be a whole one:
# otherwise "McDonald" is a CD and "Notebook" an ebook. "Hörbuch" may also end a
# compound ("Kinderhörbuch"). Checked in this order.
_HINTS = {
    "audiobook": re.compile(
        r"h(ö|oe)rbuch|\b(audio|audible|mp3)|\b(cds?|spoken word)\b"
    ),
    "ebook": re.compile(r"\b(e-?book|epub)|\b(kindle|electronic)\b"),
    "print": re.compile(
        r"\b(paperback|hardcover|hardback|taschenbuch|gebunden)|\bprint\b"
    ),
}


def detect_media(*hints: Optional[str]) -> str:
    """Guess the media type of one edition from its format and titles."""
    blob = " ".join(h for h in hints if h).lower()
    for media, pattern in _HINTS.items():
        if pattern.search(blob):
            return media
    return "unknown"


def detect_common_media(formats: Optional[Iterable[str]], title: Optional[str]) -> str:
    """Guess the media type of a work from the formats of all its editions.

    Most books exist in several, and nothing says which one the user holds. So
    this only answers when every format listed points to the same media type.
    """
    found = {detect_media(fmt, title) for fmt in formats or [None]}
    return found.pop() if len(found) == 1 else "unknown"
