"""Helpers shared by every `Registry` implementation (the in-memory fake and the PostgreSQL one), so both apply
exactly the same normalisation and the same checks."""
from __future__ import annotations

import json
import unicodedata
import uuid

from pydantic import BaseModel

from services.contracts import errors


def key_of(kind: str, value: str) -> str:
    """Accept both `OBL-1` and `obligation:OBL-1`."""
    prefix = kind + ":"
    return value[len(prefix):] if value.startswith(prefix) else value


def identity(name: str) -> str:
    """Compare identities robustly: NFKC (full-width forms), no whitespace or invisible format characters, casefold."""
    folded = unicodedata.normalize("NFKC", name)
    return "".join(c for c in folded if not c.isspace() and unicodedata.category(c) not in ("Cf", "Cc")).casefold()


def uuid5(*parts: str) -> str:
    """Content-addressed id. The parts are JSON-encoded, so ("a|b", "c") and ("a", "b|c") never collide."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, json.dumps(parts, ensure_ascii=True)))


def assert_storable(value, where: str = "value") -> None:
    """What PostgreSQL cannot hold is refused by every implementation, so the fake and the real registry agree:
    NUL characters in text and integers beyond 64 bits. (The message never echoes the value.)"""
    if isinstance(value, str):
        if "\x00" in value:
            raise errors.SchemaFailure(f"{where}: text may not contain a NUL character")
    elif isinstance(value, int) and not isinstance(value, bool):
        if not -(2**63) <= value < 2**63:
            raise errors.SchemaFailure(f"{where}: integer out of range")
    elif isinstance(value, list):
        for v in value:
            assert_storable(v, where)
    elif isinstance(value, dict):
        for k, v in value.items():
            assert_storable(k, where)
            assert_storable(v, where)


def assert_int32(value: int | None, where: str) -> None:
    if value is not None and not -(2**31) <= value < 2**31:
        raise errors.SchemaFailure(f"{where}: integer out of range")


def checked[M: BaseModel](model: type[M], obj: M) -> M:
    """Re-validate an incoming object (nested dicts can be edited after validation; model_copy skips validation)."""
    try:
        out = model.model_validate(obj.model_dump(warnings=False))
    except (ValueError, TypeError, AttributeError) as e:
        raise errors.SchemaFailure(f"{model.__name__} failed re-validation on the way in") from e
    assert_storable(out.model_dump(mode="json"), model.__name__)
    return out


def assert_plain_json(value, where: str) -> None:
    """Free-form obligation fields may hold only str, int, bool, None, lists and dicts with string keys. A float or a
    Decimal would not survive a round trip through the database unchanged (and money is never a float)."""
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, list):
        for v in value:
            assert_plain_json(v, where)
        return
    if isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str):
                raise errors.SchemaFailure(f"{where}: keys must be strings")
            assert_plain_json(v, where)
        return
    raise errors.SchemaFailure(f"{where}: {type(value).__name__} is not allowed (write decimals as strings)")


def assert_result_hash(report) -> None:
    """Invariant 5: a stored backtest result must carry the hash of its own content."""
    from services.rules.backtest import verify_result_hash  # imported late: the rules package is heavy

    if not verify_result_hash(report):
        raise errors.SchemaFailure("the impact report's result_hash does not match its content")
