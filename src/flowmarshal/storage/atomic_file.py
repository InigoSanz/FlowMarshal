"""Atomic file replacement.

Every mutable document FlowMarshal owns (``state.yaml``, checkpoint manifests)
is written to a sibling temporary file, flushed, fsynced and then moved into
place with :func:`os.replace`. A reader therefore sees either the previous
version or the new one, never a half-written file.

Writing in place would mean that a crash mid-write destroys the projection. That
is recoverable here - ``state.yaml`` can be rebuilt from the event log - but the
same helper is used for checkpoint manifests, which cannot.

Windows note: :func:`os.replace` maps to ``MoveFileEx`` with
``MOVEFILE_REPLACE_EXISTING``, which replaces the destination atomically. The
containing *directory* cannot be fsynced on Windows, so a power loss immediately
after the replace can still lose the directory entry. That is accepted: the
event log is the canonical history and can rebuild anything lost this way.
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

__all__ = ["write_bytes_atomic", "write_text_atomic", "write_yaml_atomic"]


def write_bytes_atomic(path: Path, data: bytes) -> None:
    """Replace ``path`` with ``data`` atomically.

    The temporary file is created in the destination directory so the final
    move never crosses a filesystem boundary, which would make it non-atomic.
    """
    path.parent.mkdir(parents=True, exist_ok=True)

    handle = tempfile.NamedTemporaryFile(  # noqa: SIM115 - closed explicitly below
        mode="wb",
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
        delete=False,
    )
    temporary = Path(handle.name)
    try:
        with handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        # Path.replace is os.replace: atomic, and it overwrites on Windows too.
        temporary.replace(path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def write_text_atomic(path: Path, text: str, *, encoding: str = "utf-8") -> None:
    """Replace ``path`` with ``text``.

    Newlines are written as ``\\n`` regardless of platform so a file produced
    from PowerShell is byte-identical to one produced from CMD or CI.
    """
    write_bytes_atomic(path, text.encode(encoding))


def write_yaml_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    """Replace ``path`` with ``payload`` rendered as UTF-8 YAML.

    ``sort_keys=False`` keeps the field order of the originating model, which
    makes hand-reading a ``state.yaml`` far easier than alphabetical order does.
    """
    text = yaml.safe_dump(
        dict(payload),
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
    )
    write_text_atomic(path, text)
