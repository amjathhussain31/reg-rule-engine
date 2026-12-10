"""Artefact IDs (`<kind>:<key>`) and hash helpers (Master Context 27.2).

These are the exact strings used in the gateway's `X-Input-Artifacts` header and in classification labels.
The rule hash itself is defined in section 6.6 (`services.rules.dsl.canonical.rule_hash`), not here.
"""
from __future__ import annotations

import hashlib
import re
import uuid
from dataclasses import dataclass


class IdError(ValueError):
    """A malformed artefact ID or hash."""


_NAME = r"[A-Za-z0-9][A-Za-z0-9._-]*"


def _is_uuid(key: str) -> bool:
    try:
        return str(uuid.UUID(key)) == key  # canonical lower-case form only
    except ValueError:
        return False


# kind -> predicate on the key part
_RULES = {
    "circular": lambda k: re.fullmatch(_NAME, k) is not None,
    "clause": lambda k: re.fullmatch(_NAME + r"/\S+", k) is not None,  # <circular key>/<path>, e.g. CIR-1/4.2(b)
    "obligation": lambda k: re.fullmatch(r"OBL-[A-Z0-9-]+", k) is not None,
    "mapping": _is_uuid,
    "rule": lambda k: _split_rule(k) is not None,
    "impact": _is_uuid,
    "pack": _is_uuid,
    "snapshot": lambda k: re.fullmatch(_NAME, k) is not None,
    "approval": _is_uuid,
    "deployment": _is_uuid,
}
KINDS = tuple(_RULES)


def _split_rule(key: str) -> tuple[str, int] | None:
    m = re.fullmatch(r"(" + _NAME + r")@([1-9][0-9]*)", key)
    return (m.group(1), int(m.group(2))) if m else None


@dataclass(frozen=True)
class ArtifactId:
    kind: str
    key: str

    def __str__(self) -> str:
        return f"{self.kind}:{self.key}"


def make_id(kind: str, key: str) -> str:
    """Build and validate an artefact ID string."""
    return str(parse_id(f"{kind}:{key}"))


def parse_id(text: str, kind: str | None = None) -> ArtifactId:
    """Parse `<kind>:<key>`. Raises IdError if malformed, or if `kind` is given and differs."""
    if not isinstance(text, str) or ":" not in text:
        raise IdError(f"not an artefact id: {text!r}")
    k, key = text.split(":", 1)
    check = _RULES.get(k)
    if check is None:
        raise IdError(f"unknown artefact kind {k!r} in {text!r}")
    if not key or not check(key):
        raise IdError(f"malformed {k} key in {text!r}")
    if kind is not None and k != kind:
        raise IdError(f"expected a {kind} id, got {text!r}")
    return ArtifactId(k, key)


def rule_artifact_id(rule_id: str, version: int) -> str:
    """`rule:<rule_id>@<version>`; versions start at 1."""
    return make_id("rule", f"{rule_id}@{version}")


def split_rule_key(key: str) -> tuple[str, int]:
    out = _split_rule(key)
    if out is None:
        raise IdError(f"malformed rule key {key!r}")
    return out


_HASH = re.compile(r"sha256:[0-9a-f]{64}")


def is_hash(text: object) -> bool:
    return isinstance(text, str) and _HASH.fullmatch(text) is not None


def check_hash(text: str) -> str:
    if not is_hash(text):
        raise IdError(f"not a sha256 hash: {text!r}")
    return text


def sha256_of(data: str | bytes) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return "sha256:" + hashlib.sha256(raw).hexdigest()
