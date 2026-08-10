"""Best-effort redaction of secrets in text FlowMarshal keeps.

A deliberate statement of limits: **this cannot detect an arbitrary secret.** A
random 40-character string is indistinguishable from a commit hash, and a
password chosen to look like prose will look like prose. What this does is
catch the shapes that are known to leak - flags that carry keys, ``Bearer``
headers, provider token prefixes - so that an obvious credential does not end up
in a log file that gets pasted into an issue.

Everything here is configurable, because the known shapes change faster than
FlowMarshal releases. See ``docs/managed-execution.md``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

__all__ = ["REDACTED", "RedactionPolicy", "default_redaction_patterns", "default_secret_flags"]

#: What replaces a match. Fixed, so its presence is greppable in a log.
REDACTED = "[REDACTED]"


def default_redaction_patterns() -> tuple[str, ...]:
    """Regular expressions whose matches are replaced wherever they appear.

    Deliberately narrow. A pattern that matched anything long and random would
    redact commit hashes and file digests, and a log full of ``[REDACTED]`` is
    read by nobody.
    """
    return (
        # Provider key prefixes, which are unambiguous by construction.
        r"sk-[A-Za-z0-9_\-]{16,}",
        r"ghp_[A-Za-z0-9]{20,}",
        r"gho_[A-Za-z0-9]{20,}",
        r"github_pat_[A-Za-z0-9_]{20,}",
        r"xox[baprs]-[A-Za-z0-9\-]{10,}",
        # Authorization headers and assignments to key-shaped names.
        r"(?i)\bbearer\s+[A-Za-z0-9._\-]{12,}",
        r"(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|password)"
        r"\s*[:=]\s*\S+",
    )


def default_secret_flags() -> tuple[str, ...]:
    """Argument names whose *value* is replaced when building a command line.

    Matched case-insensitively, both as ``--flag value`` and ``--flag=value``.
    """
    return (
        "--api-key",
        "--apikey",
        "--token",
        "--auth-token",
        "--access-token",
        "--password",
        "--secret",
        "--client-secret",
    )


@dataclass(frozen=True, slots=True)
class RedactionPolicy:
    """The patterns and flags one FlowMarshal run redacts with."""

    patterns: tuple[str, ...] = field(default_factory=default_redaction_patterns)
    secret_flags: tuple[str, ...] = field(default_factory=default_secret_flags)

    def compiled(self) -> tuple[re.Pattern[str], ...]:
        """Compile the patterns, skipping any the user got wrong.

        An invalid pattern in configuration must not stop a run: redaction is a
        safety net, and a broken net is still better than aborting the work.
        """
        compiled: list[re.Pattern[str]] = []
        for pattern in self.patterns:
            try:
                compiled.append(re.compile(pattern))
            except re.error:
                continue
        return tuple(compiled)

    def redact_text(self, text: str) -> str:
        """Replace every known secret shape found in ``text``."""
        if not text:
            return text
        for pattern in self.compiled():
            text = pattern.sub(REDACTED, text)
        return text

    def redact_arguments(self, arguments: Sequence[str]) -> tuple[str, ...]:
        """Redact the values of secret-carrying flags in an argument list.

        Handles both ``--token abc`` and ``--token=abc``. The flag itself is
        kept: knowing that a token was passed is useful, knowing which is not.
        """
        flags = {flag.lower() for flag in self.secret_flags}
        redacted: list[str] = []
        skip_next = False

        for argument in arguments:
            if skip_next:
                redacted.append(REDACTED)
                skip_next = False
                continue

            name, separator, _ = argument.partition("=")
            if separator and name.lower() in flags:
                redacted.append(f"{name}={REDACTED}")
                continue

            if argument.lower() in flags:
                redacted.append(argument)
                skip_next = True
                continue

            redacted.append(self.redact_text(argument))

        return tuple(redacted)


def redact_all(policy: RedactionPolicy, lines: Iterable[str]) -> tuple[str, ...]:
    """Redact a batch of lines with one compiled policy."""
    return tuple(policy.redact_text(line) for line in lines)
