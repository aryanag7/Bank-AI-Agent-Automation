"""
Redaction — a defense-in-depth scrubber applied to free-form text
captured from the live page before it's persisted into replay evidence
(business-outcome/hard-failure detail text, failed-step exception
messages) — the assignment's "never persist secrets or raw sensitive
data... into artifacts or logs" (§3.4).

Deliberately NOT applied to an artifact's declared `outputs` (e.g. a
savings balance) — that's the capability's actual, intended deliverable;
redacting it would just make the system useless. This only guards
*incidental* page content that ends up in debug/error text a caller never
asked for and shouldn't have to store just to get a useful error message.
"""

from __future__ import annotations

import re

_LONG_DIGITS = re.compile(r"\d{5,}")
_DOLLAR_AMOUNT = re.compile(r"\$[\d,]+\.\d{2}")
_SECRET_KV = re.compile(r"(?i)(password|token|secret|api[_-]?key)\s*[:=]\s*\S+")


def _mask_digits(match: re.Match) -> str:
    s = match.group(0)
    if len(s) <= 4:
        return "•" * len(s)
    return s[:2] + "•" * (len(s) - 4) + s[-2:]


def redact_text(text: str, *, max_length: int = 500) -> str:
    """Masks common secret key=value pairs, dollar amounts, and long
    digit runs (account/card/ID-like numbers) in free-form text before
    it's written to a persisted log or evidence file. Also truncates, as
    a secondary guard against accidentally dumping an entire page's
    contents into what should be a short error field."""
    redacted = _SECRET_KV.sub(lambda m: f"{m.group(1)}=REDACTED", text)
    redacted = _DOLLAR_AMOUNT.sub("$•••.••", redacted)
    redacted = _LONG_DIGITS.sub(_mask_digits, redacted)
    return redacted[:max_length]
