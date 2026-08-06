"""Console output decoding.

A Spanish Windows console hands back cp850/cp1252 while most modern CLIs emit
UTF-8, sometimes in the same session. Decoding is therefore best-effort and
never raises: garbled diagnostics are recoverable, a crashed ``doctor`` is not.
"""

from __future__ import annotations

import locale

__all__ = ["decode_stream"]


def decode_stream(data: bytes | None, *, encoding: str | None = None) -> str:
    """Decode captured process output.

    Tries, in order: an explicit ``encoding``, UTF-8, and the console's
    preferred encoding. Falls back to UTF-8 with replacement characters so the
    function is total.
    """
    if not data:
        return ""

    candidates: list[str] = []
    if encoding:
        candidates.append(encoding)
    candidates.append("utf-8")
    preferred = locale.getpreferredencoding(False)
    if preferred:
        candidates.append(preferred)

    for candidate in candidates:
        try:
            return data.decode(candidate)
        except (UnicodeDecodeError, LookupError):
            continue

    return data.decode("utf-8", errors="replace")
