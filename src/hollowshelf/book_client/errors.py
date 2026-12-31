"""Why a source gave no answer.

"Nothing found" is an answer, not a failure: providers return ``None`` or an
empty list for that and raise ``LookupFailed`` when they couldn't find out.
"""

from __future__ import annotations

from enum import Enum


class FailureReason(Enum):
    UNREACHABLE = "unreachable"  # offline, DNS, connection refused or dropped
    TIMEOUT = "timeout"  # too slow, for one request or the whole lookup
    RATE_LIMITED = "rate limited"  # HTTP 429
    ERROR = "error"  # anything else: HTTP 5xx, an unreadable answer, a bug


class LookupFailed(Exception):
    def __init__(self, reason: FailureReason):
        super().__init__(reason.value)
        self.reason = reason
