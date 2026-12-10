"""Helpers shared by every `Registry` implementation (the in-memory fake and the PostgreSQL one), so both apply
exactly the same normalisation and the same checks."""
from __future__ import annotations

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
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "|".join(parts)))


def checked[M: BaseModel](model: type[M], obj: M) -> M:
    """Re-validate an incoming object (nested dicts can be edited after validation; model_copy skips validation)."""
    try:
        return model.model_validate(obj.model_dump(warnings=False))
    except (ValueError, TypeError, AttributeError) as e:
        raise errors.SchemaFailure(f"{model.__name__} failed re-validation on the way in") from e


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
