# Recorded metadata responses

Real responses from Open Library (recorded 2026-12-31) and Google Books (taken
from the app's lookup cache), used by `tests/test_parsers.py`.

They are trimmed: fields far from what the parsers read are dropped, long lists
in `openlibrary_search.json` are cut to six entries, and descriptions are
replaced by placeholder text. `openlibrary_search.json` combines hits from two
searches. All other values are as the API sent them.
