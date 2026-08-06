"""Identifier generation.

Ids are random rather than sequential on purpose: a global counter would need a
shared, locked file and would still race between two FlowMarshal processes. A
random suffix has no such coordination problem.
"""

from __future__ import annotations

import secrets
import uuid
from abc import ABC, abstractmethod
from datetime import datetime

__all__ = [
    "ASSIGNMENT_PREFIX",
    "CHECKPOINT_PREFIX",
    "EXECUTION_PREFIX",
    "TASK_PREFIX",
    "TOKEN_ALPHABET",
    "WORKSPACE_PREFIX",
    "IdGenerator",
    "SecretsIdGenerator",
    "SequentialIdGenerator",
]

TASK_PREFIX = "FM"
ASSIGNMENT_PREFIX = "ASG"
CHECKPOINT_PREFIX = "CP"
EXECUTION_PREFIX = "EXE"
WORKSPACE_PREFIX = "WS"

#: Crockford-style base32: no I, L, O or U, so ids survive being read aloud or
#: retyped from a terminal without ambiguity.
TOKEN_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # noqa: S105 - an alphabet, not a secret

#: 8 symbols over a 32-symbol alphabet is 40 bits: ample for per-day task ids
#: and short enough to type.
TOKEN_LENGTH = 8


class IdGenerator(ABC):
    """Builds the identifiers used across a task's lifetime.

    Subclasses provide randomness; the formatting is shared so every id in the
    system is recognisable at a glance.
    """

    __slots__ = ()

    @abstractmethod
    def token(self, length: int = TOKEN_LENGTH) -> str:
        """Return an opaque uppercase token of ``length`` symbols."""

    @abstractmethod
    def new_event_id(self) -> str:
        """Return a globally unique event identifier."""

    def new_task_id(self, moment: datetime) -> str:
        """Build ``FM-YYYYMMDD-XXXXXXXX`` for a task created at ``moment``."""
        return f"{TASK_PREFIX}-{moment:%Y%m%d}-{self.token()}"

    def new_assignment_id(self) -> str:
        """Build ``ASG-XXXXXXXX``."""
        return f"{ASSIGNMENT_PREFIX}-{self.token()}"

    def new_checkpoint_id(self) -> str:
        """Build ``CP-XXXXXXXX``."""
        return f"{CHECKPOINT_PREFIX}-{self.token()}"

    def new_execution_id(self) -> str:
        """Build ``EXE-XXXXXXXX``."""
        return f"{EXECUTION_PREFIX}-{self.token()}"

    def new_workspace_id(self) -> str:
        """Build ``WS-XXXXXXXX``.

        A workspace is identified by this, never by its path or branch name:
        both are derived from it, and both can be moved or renamed outside
        FlowMarshal.
        """
        return f"{WORKSPACE_PREFIX}-{self.token()}"


class SecretsIdGenerator(IdGenerator):
    """Production generator backed by :mod:`secrets`."""

    __slots__ = ()

    def token(self, length: int = TOKEN_LENGTH) -> str:
        if length < 1:
            msg = f"token length must be at least 1, got {length}"
            raise ValueError(msg)
        return "".join(secrets.choice(TOKEN_ALPHABET) for _ in range(length))

    def new_event_id(self) -> str:
        return str(uuid.uuid4())


class SequentialIdGenerator(IdGenerator):
    """Deterministic generator for tests.

    Produces ``00000001``, ``00000002``, ... so assertions can name exact ids
    instead of matching patterns.
    """

    __slots__ = ("_counter", "_event_counter")

    def __init__(self, *, start: int = 1) -> None:
        self._counter = start
        self._event_counter = start

    def token(self, length: int = TOKEN_LENGTH) -> str:
        value = self._counter
        self._counter += 1
        return f"{value:0{length}d}"[-length:]

    def new_event_id(self) -> str:
        value = self._event_counter
        self._event_counter += 1
        return f"00000000-0000-4000-8000-{value:012d}"
