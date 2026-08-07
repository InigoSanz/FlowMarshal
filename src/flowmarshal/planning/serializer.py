"""Canonical serialisation and digests for plan revisions.

A revision's digest is what an approval refers to, so it has to be reproducible
and verifiable outside FlowMarshal. The digest is therefore taken over the exact
bytes written to disk, which means anyone can check it::

    sha256sum revisions/0002.yaml

Canonical means sorted keys and one fixed dump style. Two runs that produce the
same model produce the same bytes, so an unchanged plan keeps its digest.
"""

from __future__ import annotations

import hashlib
from typing import Any

import yaml
from pydantic import BaseModel

__all__ = ["canonical_bytes", "canonical_text", "compute_digest", "digest_of"]

#: Prefix so a digest is never mistaken for a bare hex blob in a log line.
DIGEST_PREFIX = "sha256:"


def canonical_text(model: BaseModel) -> str:
    """Render a model as canonical YAML.

    ``sort_keys=True`` is the whole point: field order must not change a digest,
    and a human diffing two revisions should see only what actually changed.
    """
    payload: dict[str, Any] = model.model_dump(mode="json")
    return yaml.safe_dump(
        payload,
        sort_keys=True,
        allow_unicode=True,
        default_flow_style=False,
        width=100,
    )


def canonical_bytes(model: BaseModel) -> bytes:
    """The exact bytes a revision artefact contains."""
    return canonical_text(model).encode("utf-8")


def digest_of(data: bytes) -> str:
    """SHA-256 of raw bytes, prefixed."""
    return f"{DIGEST_PREFIX}{hashlib.sha256(data).hexdigest()}"


def compute_digest(model: BaseModel) -> str:
    """Digest of a model's canonical form.

    Equal to ``digest_of(canonical_bytes(model))``, which is what makes the
    on-disk artefact verifiable with any SHA-256 tool.
    """
    return digest_of(canonical_bytes(model))
