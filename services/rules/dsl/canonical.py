"""Canonical JSON and content hash.

The hash is what approval tokens bind to, so it must depend on rule *content*
only. Excluded: `status` and `version` (lifecycle metadata that changes after
approval). Normalised: the `when` text (printed from the AST), decimal strings,
and order-insensitive lists (segments, channels, group_by).
"""
from __future__ import annotations

import hashlib
import json

from . import ast as A
from .schema import CompiledRule, parse_value, validate_rule

HASH_EXCLUDED = ("status", "version")


def _reject_floats(obj) -> None:
    if isinstance(obj, float):
        raise ValueError("floating point values are not allowed in canonical rules")
    if isinstance(obj, dict):
        for v in obj.values():
            _reject_floats(v)
    elif isinstance(obj, list):
        for v in obj:
            _reject_floats(v)


def canonical_dict(compiled: CompiledRule) -> dict:
    rule = compiled.rule
    data = rule.model_dump(mode="json", by_alias=True, exclude_none=True)
    data["when"] = A.to_canonical(compiled.when_ast)
    scope = data.get("scope", {})
    for key in ("segments", "channels"):
        if key in scope:
            scope[key] = sorted(set(scope[key]))
    agg = data.get("aggregate")
    if agg:
        agg["group_by"] = sorted(agg["group_by"])
        agg["value"] = A.fmt_decimal(parse_value(rule.aggregate.value))
    _reject_floats(data)
    return data


def canonical_json(rule_or_data, *, for_hash: bool = False) -> str:
    compiled = validate_rule(rule_or_data) if not isinstance(rule_or_data, CompiledRule) else rule_or_data
    data = canonical_dict(compiled)
    if for_hash:
        for k in HASH_EXCLUDED:
            data.pop(k, None)
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def rule_hash(rule_or_data) -> str:
    text = canonical_json(rule_or_data, for_hash=True)
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
