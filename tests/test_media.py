"""Guessing print, ebook or audiobook from metadata (LKP-005)."""

from __future__ import annotations

import pytest

from hollowshelf.book_client.media import detect_common_media, detect_media


@pytest.mark.parametrize(
    ("hint", "media"),
    [
        ("Audio CD", "audiobook"),
        ("MP3 CD", "audiobook"),
        ("Audio cassette", "audiobook"),
        ("Audible Audio Edition", "audiobook"),
        ("preloaded digital audio player", "audiobook"),
        ("Hörbuch-Download", "audiobook"),
        ("Das Kinderhörbuch", "audiobook"),
        ("eBook", "ebook"),
        ("E-book", "ebook"),
        ("Kindle Edition", "ebook"),
        ("Electronic resource", "ebook"),
        ("perfect paperback", "print"),
        ("Hardcover", "print"),
        ("Taschenbuch", "print"),
        ("Gebundene Ausgabe", "print"),
        ("Karton Kapak", "unknown"),
        (None, "unknown"),
    ],
)
def test_format_names(hint, media):
    assert detect_media(hint) == media


@pytest.mark.parametrize(
    "title",
    [
        "Old McDonald Had a Farm",  # cd
        "Claudio und die Stadt",  # audio
        "The Unspoken Name",  # spoken
        "The Notebook",  # ebook
        "The Facebook Effect",  # ebook
        "Blueprint",  # print
    ],
)
def test_keywords_inside_other_words_do_not_count(title):
    assert detect_media(title) == "unknown"


@pytest.mark.parametrize(
    ("formats", "media"),
    [
        (["Paperback", "hardcover", "Taschenbuch"], "print"),
        (["Audio CD", "Audio cassette"], "audiobook"),
        (["Paperback", "Audio CD"], "unknown"),
        (["Paperback", "eBook"], "unknown"),
        (["Library Binding", "Audio CD"], "unknown"),  # one of them isn't known
        ([], "unknown"),
        (None, "unknown"),
    ],
)
def test_editions_have_to_agree(formats, media):
    assert detect_common_media(formats, "Dune") == media


def test_a_telling_title_counts_without_formats():
    assert detect_common_media(None, "Dune (Hörbuch)") == "audiobook"
