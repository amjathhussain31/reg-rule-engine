"""Snapshot store (P2.3, Master Context sections 5.4 and 12): Parquet files, masked, pinned by id and hash.

Why it looks like this:
- A backtest result is pinned to (rule hash, SNAPSHOT HASH, engine version) (invariant 5), so the snapshot hash must
  change when any value changes and must NOT change when only the file encoding does. It is therefore a hash over
  canonical row content (sorted rows, plain decimal strings, ISO timestamps), not over the Parquet bytes, which depend
  on the pyarrow version. Loading re-computes it: a edited file fails verification.
- Identifiers are replaced by keyed HMAC tokens, so equality survives (grouping and windows work on masked data) but
  the original cannot be recovered without the key. The key is never stored; only an operator-chosen key id is.
- Real data must be masked, and stays RESTRICTED (spec 5.1: transaction rows are RESTRICTED; lowering anything derived
  from them is a declassification decision for the owner, not a default). Unmasked data is allowed only when declared
  synthetic.
- A snapshot is immutable: same id and same content and same settings is a no-op, anything else is a Conflict.
- The data is the authority, not the metadata: `load` checks the columns, their types, the row count and the content
  hash against the metadata, and the metadata carries its own hash. Those catch accidents and naive edits; someone who
  can rewrite the whole directory can still forge it, so the directory needs file permissions (and signing later).
- Error messages never contain row values or identifiers (they travel into logs and workflow failures).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import shutil
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from services.contracts import errors, ids
from services.registry.labels import Label

from .dsl.fields import FIELDS, MAX_ABS_AMOUNT, MAX_ABS_INT_FIELD, T

FORMAT = 1
MASKING_LEVELS = ("none", "pseudonymised")
MASKED_FIELDS = ("txn.id", "customer_id", "account_id")  # identifiers; everything else is a business value
ALWAYS_REQUIRED = ("txn.id", "txn.ts")
_PREFIX = {"txn.id": "t", "customer_id": "C", "account_id": "A"}
_MIN_KEY_BYTES = 16
_HASH_RE = re.compile(r"sha256:[0-9a-f]{64}")
_KEY_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_SEGMENT_RE = re.compile(r"[a-z0-9_-]{1,32}")  # segment names travel into flags and reports: keep them plain
_MAX_ID_CHARS = 64
_MAX_META_BYTES = 1_000_000


@dataclass(frozen=True)
class SnapshotMeta:
    id: str  # snapshot:<name>
    hash: str
    records: int
    fields: list[str]  # DSL field names present in the data
    masking: str
    masked_fields: list[str]
    masking_key_id: str | None
    synthetic: bool
    label: Label
    created_at: datetime
    expires_at: datetime | None = None
    format: int = FORMAT
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["label"] = self.label.name
        d["created_at"] = self.created_at.isoformat()
        d["expires_at"] = self.expires_at.isoformat() if self.expires_at else None
        d["meta_hash"] = meta_hash(d)
        return d

    @staticmethod
    def from_dict(d: object) -> SnapshotMeta:
        """Every field is type-checked: an edited or malformed meta.json is a SchemaFailure, never a KeyError, a
        ValueError or an AttributeError, and `synthetic` must be a real bool (so "yes" or 1 cannot pass as true)."""
        if not isinstance(d, dict):
            raise errors.SchemaFailure("snapshot metadata is not a JSON object")
        d = dict(d)
        name = d.get("id") if isinstance(d.get("id"), str) else "?"
        stored = d.pop("meta_hash", None)
        try:
            if stored != meta_hash(d):
                raise errors.SchemaFailure(f"snapshot {name}: metadata does not match its meta hash (file edited)")
            meta = SnapshotMeta(**{**d, "label": Label.parse(d["label"]),
                                   "created_at": datetime.fromisoformat(d["created_at"]),
                                   "expires_at": (datetime.fromisoformat(d["expires_at"])
                                                  if d.get("expires_at") else None)})
            meta._check_types()
            return meta
        except errors.SchemaFailure:
            raise
        except (KeyError, TypeError, ValueError, AttributeError) as e:  # missing or unexpected key, bad date or label
            raise errors.SchemaFailure(f"snapshot {name}: metadata is malformed ({type(e).__name__})") from e

    def _check_types(self) -> None:
        def strs(v) -> bool:
            return isinstance(v, list) and all(isinstance(x, str) for x in v)

        ok = (isinstance(self.id, str) and isinstance(self.hash, str) and _HASH_RE.fullmatch(self.hash) is not None
              and type(self.records) is int and self.records >= 0 and strs(self.fields) and strs(self.masked_fields)
              and self.masking in MASKING_LEVELS and type(self.synthetic) is bool and type(self.format) is int
              and isinstance(self.extra, dict) and self.created_at.tzinfo is not None
              and (self.expires_at is None or self.expires_at.tzinfo is not None)
              and (self.masking_key_id is None
                   or (isinstance(self.masking_key_id, str) and _KEY_ID_RE.fullmatch(self.masking_key_id))))
        if not ok:
            raise errors.SchemaFailure(f"snapshot {self.id}: metadata has a field of the wrong type or value")


_NOT_HASHED = ("created_at", "meta_hash")  # expires_at and extra carry meaning (retention, free-form data): hashed


def meta_hash(d: dict) -> str:
    """Hash of the metadata (everything but the creation time). It catches edits, not a forger who recomputes it."""
    body = {k: v for k, v in d.items() if k not in _NOT_HASHED}
    return "sha256:" + hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _read_json(path: Path):
    try:
        return json.loads(path.read_text())
    except (ValueError, UnicodeDecodeError, RecursionError) as e:  # not JSON, not text, or nested too deeply
        raise errors.SchemaFailure(f"{path.parent.name}: meta.json is not valid JSON") from e


def _assert_protection_intact(meta: SnapshotMeta) -> None:
    """Real data must still carry the protection create() gave it, even if meta.json was edited and re-hashed:
    RESTRICTED, pseudonymised, with every identifier masked. (A stronger pin, outside the file, is a P1.3 item.)"""
    if meta.synthetic is True:
        return
    expected = {n for n in MASKED_FIELDS if n in meta.fields}
    if (meta.label < Label.RESTRICTED or meta.masking != "pseudonymised" or set(meta.masked_fields) != expected
            or not meta.masking_key_id):
        raise errors.SchemaFailure(f"{meta.id}: metadata of real data lacks its RESTRICTED label or masking")


def _arrow_type(f) -> pa.DataType:
    if f.type is T.TS:
        return pa.timestamp("us")
    if f.name == "txn.amount":
        return pa.decimal128(18, 2)
    if f.type is T.NUM:
        return pa.int64()
    return pa.string()


def arrow_schema(names: Sequence[str] | None = None) -> pa.Schema:
    chosen = [FIELDS[n] for n in FIELDS if names is None or n in names]
    return pa.schema([pa.field(f.column, _arrow_type(f), nullable=True) for f in chosen])


def _key(snapshot_id: str) -> str:
    """Accept `snapshot:<name>` or the bare name; the name is a plain identifier, never a path."""
    if len(snapshot_id) > 2 * _MAX_ID_CHARS:  # before parsing, so an error never echoes a huge untrusted string
        raise errors.SchemaFailure(f"snapshot ids are at most {_MAX_ID_CHARS} characters")
    try:
        key = ids.parse_id(snapshot_id if ":" in snapshot_id else f"snapshot:{snapshot_id}", "snapshot").key
    except ids.IdError as e:
        raise errors.SchemaFailure(f"bad snapshot id: {e}") from e
    if len(key) > _MAX_ID_CHARS:
        raise errors.SchemaFailure(f"snapshot ids are at most {_MAX_ID_CHARS} characters")
    return key


def _token(key: bytes, field_name: str, value: str) -> str:
    mac = hmac.new(key, f"{field_name}\0{value}".encode(), hashlib.sha256).hexdigest()[:20]
    return _PREFIX[field_name] + mac


def _check_and_normalise(record: dict, names: Sequence[str], row: int) -> dict:
    out = {}
    for n in names:
        f, v = FIELDS[n], record.get(n)
        where = f"row {row}, field {n}"  # never the value or the row's identifiers
        if v is None:
            if not f.nullable:
                raise errors.SchemaFailure(f"{where}: null, but this field may not be null")
            out[n] = None
        elif f.type is T.TS:
            if not isinstance(v, datetime):
                raise errors.SchemaFailure(f"{where}: must be a datetime")
            out[n] = v.astimezone(UTC).replace(tzinfo=None) if v.tzinfo else v  # stored as naive UTC
        elif n == "txn.amount":
            if isinstance(v, (float, bool)) or not isinstance(v, (Decimal, str, int)):
                raise errors.SchemaFailure(f"{where}: must be a Decimal, never a float or a bool")
            try:
                d = Decimal(v)
            except InvalidOperation as e:
                raise errors.SchemaFailure(f"{where}: not a decimal number") from e
            if not d.is_finite() or abs(d) >= MAX_ABS_AMOUNT or d != d.quantize(Decimal("0.01")):
                raise errors.SchemaFailure(f"{where}: outside the data contract (2 decimals, bounded)")
            out[n] = d.quantize(Decimal("0.01"))
        elif f.type is T.NUM:
            if isinstance(v, bool) or not isinstance(v, int) or abs(v) > MAX_ABS_INT_FIELD:
                raise errors.SchemaFailure(f"{where}: outside the data contract (bounded integer)")
            out[n] = v
        else:
            if not isinstance(v, str) or not v.isascii():
                raise errors.SchemaFailure(f"{where}: must be an ASCII string (lower/upper are ASCII-only in v1)")
            if n == "customer.segment" and not _SEGMENT_RE.fullmatch(v):
                raise errors.SchemaFailure(f"{where}: segment names are 1 to 32 characters of a-z, 0-9, _ or -")
            out[n] = v
    return out


def _canonical_cell(v):
    if isinstance(v, datetime):
        return v.isoformat(timespec="microseconds")
    if isinstance(v, Decimal):
        return format(v, "f")
    return v


def content_hash(table: pa.Table) -> str:
    """Hash of the canonical content: field list, then one JSON line per row, in the table's (sorted) order."""
    h = hashlib.sha256()
    cols = list(table.schema.names)
    header = {"format": FORMAT, "columns": [[f.name, str(f.type)] for f in table.schema]}  # types count: a string
    h.update(json.dumps(header, separators=(",", ":")).encode() + b"\n")  # column is not a decimal column
    for row in table.to_pylist():
        line = json.dumps([_canonical_cell(row[c]) for c in cols], separators=(",", ":"), ensure_ascii=True)
        h.update(line.encode() + b"\n")
    return "sha256:" + h.hexdigest()


def _fsync(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class ParquetSnapshotStore:
    """Implements the `SnapshotStore` protocol (`list`, `meta`) plus creation and loading."""

    def __init__(self, root: Path | str, *, clock: Callable[[], datetime] | None = None) -> None:
        self.root = Path(root)
        self._clock = clock or (lambda: datetime.now(UTC))

    # ---- protocol -------------------------------------------------------------------------------------------
    def list(self) -> list[str]:
        if not self.root.exists():
            return []
        return sorted(f"snapshot:{p.parent.name}" for p in self.root.glob("*/meta.json")
                      if not p.parent.name.startswith("."))  # temporary directories are never snapshots

    def meta(self, snapshot_id: str) -> dict:
        return self._meta(snapshot_id).to_dict()

    # ---- creation -------------------------------------------------------------------------------------------
    def create(self, snapshot_id: str, records: Sequence[dict], *, masking: str = "pseudonymised",
               masking_key: bytes | None = None, masking_key_id: str | None = None, synthetic: bool = False,
               label: Label | None = None, expires_at: datetime | None = None,
               fields: Sequence[str] | None = None) -> SnapshotMeta:
        key = _key(snapshot_id)
        if masking not in MASKING_LEVELS:
            raise ValueError(f"masking must be one of {MASKING_LEVELS}")
        if masking == "none" and not synthetic:
            raise errors.PolicyViolation("real data must be masked: unmasked snapshots must be declared synthetic")
        if masking == "pseudonymised":
            if masking_key is None or len(masking_key) < _MIN_KEY_BYTES or len(set(masking_key)) < 8:
                raise ValueError(f"masking_key must be at least {_MIN_KEY_BYTES} bytes with some variety")
            if not masking_key_id or not _KEY_ID_RE.fullmatch(masking_key_id):
                raise ValueError("masking_key_id (a short name for the key, never the key) is required")
        if not records and fields is None:
            raise ValueError("no records")
        names = list(fields) if fields is not None else [n for n in FIELDS if all(n in r for r in records)]
        unknown = [n for n in names if n not in FIELDS]
        if unknown:
            raise errors.SchemaFailure(f"unknown fields {unknown}")
        names = [n for n in FIELDS if n in names]  # canonical order
        for n in ALWAYS_REQUIRED:
            if n not in names:
                raise errors.SchemaFailure(f"every snapshot needs {n}")

        rows = [_check_and_normalise(r, names, i) for i, r in enumerate(records)]
        masked = [n for n in MASKED_FIELDS if n in names] if masking == "pseudonymised" else []
        for r in rows:
            for n in masked:
                if r[n] is not None:
                    r[n] = _token(masking_key, n, r[n])
        if len({r["txn.id"] for r in rows}) != len(rows):
            raise errors.SchemaFailure("duplicate txn.id in the snapshot")
        rows.sort(key=lambda r: (r["txn.ts"], r["txn.id"]))
        table = pa.Table.from_pylist([{FIELDS[n].column: r[n] for n in names} for r in rows],
                                     schema=arrow_schema(names)) if rows else arrow_schema(names).empty_table()
        digest = content_hash(table)
        floor = Label.PUBLIC if synthetic else Label.RESTRICTED  # spec 5.1: real transaction rows are RESTRICTED
        meta = SnapshotMeta(
            id=f"snapshot:{key}", hash=digest, records=table.num_rows, fields=names, masking=masking,
            masked_fields=masked, masking_key_id=masking_key_id if masking == "pseudonymised" else None,
            synthetic=synthetic,
            label=max(floor, label if label is not None else floor),  # a caller can raise the label, never lower it
            created_at=self._clock(), expires_at=expires_at)

        final = self.root / key
        same = self._same_snapshot(final, meta)
        if same is not None:
            return same
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = Path(tempfile.mkdtemp(dir=self.root, prefix=".tmp-"))  # only ever clean up OUR temporary directory
        try:
            pq.write_table(table, tmp / "data.parquet", compression="zstd")
            (tmp / "meta.json").write_text(json.dumps(meta.to_dict(), indent=2, sort_keys=True))
            for f in tmp.iterdir():
                _fsync(f)
            try:
                os.rename(tmp, final)  # one atomic step publishes data and metadata together
            except OSError:
                same = self._same_snapshot(final, meta)  # someone else published it first
                if same is not None:
                    return same
                raise
        finally:
            if tmp.exists():
                shutil.rmtree(tmp, ignore_errors=True)
        return meta

    def _same_snapshot(self, final: Path, meta: SnapshotMeta) -> SnapshotMeta | None:
        """None if nothing is published under this id; the stored meta if it is identical in everything that carries
        meaning (so a second create is a no-op); otherwise Conflict."""
        path = final / "meta.json"
        if not path.exists():
            return None
        old = SnapshotMeta.from_dict(_read_json(path))
        keep = {k: v for k, v in meta.to_dict().items() if k not in ("created_at", "meta_hash")}
        have = {k: v for k, v in old.to_dict().items() if k not in ("created_at", "meta_hash")}
        if keep == have:
            return old
        raise errors.Conflict(f"snapshot {meta.id} exists with different content or settings; snapshots are immutable")

    # ---- reading --------------------------------------------------------------------------------------------
    def load(self, snapshot_id: str) -> pa.Table:
        """The snapshot as an Arrow table (only the columns it has). Always verified: the columns and their types must
        be exactly what the metadata says, and the row count and content hash must match."""
        return self.load_verified(snapshot_id)[1]

    def load_verified(self, snapshot_id: str) -> tuple[SnapshotMeta, pa.Table]:
        """The metadata and the table, from ONE read of the metadata, so what is reported (hash, label, fields) is
        exactly what the data was verified against."""
        meta = self._meta(snapshot_id)
        table = self._load_unverified(snapshot_id)
        if not table.schema.equals(arrow_schema(meta.fields)):
            raise errors.SchemaFailure(f"snapshot {meta.id}: columns or types differ from its metadata")
        if table.num_rows != meta.records:
            raise errors.SchemaFailure(f"snapshot {meta.id}: row count differs from its metadata")
        if content_hash(table) != meta.hash:
            raise errors.SchemaFailure(f"snapshot {meta.id}: content hash does not match its metadata (file changed)")
        return meta, table

    def _load_unverified(self, snapshot_id: str) -> pa.Table:
        """For tests and repair tools only: nothing in a service path may skip verification."""
        key = _key(snapshot_id)
        if not self._meta_path(key).exists():
            raise errors.NotFound(f"snapshot {snapshot_id}")
        return pq.read_table(self._meta_path(key).parent / "data.parquet")

    def load_full(self, snapshot_id: str) -> pa.Table:
        """All DSL columns, the ones the snapshot lacks filled with NULL. A rule that needs a missing field must be
        stopped earlier as UNBACKTESTABLE; this just keeps the SQL table shape fixed."""
        return self.load_full_verified(snapshot_id)[1]

    def load_full_verified(self, snapshot_id: str) -> tuple[SnapshotMeta, pa.Table]:
        meta, table = self.load_verified(snapshot_id)
        arrays = []
        for f in FIELDS.values():
            if f.column in table.schema.names:
                arrays.append(table.column(f.column))
            else:
                arrays.append(pa.nulls(table.num_rows, type=_arrow_type(f)))
        return meta, pa.table(arrays, schema=arrow_schema())

    def records(self, snapshot_id: str) -> list[dict]:
        """Rows as dicts keyed by DSL field name (every field present; missing ones are None)."""
        table = self.load_full(snapshot_id)
        by_col = {f.column: f.name for f in FIELDS.values()}
        return [{by_col[c]: v for c, v in row.items()} for row in table.to_pylist()]

    def is_expired(self, snapshot_id: str, now: datetime) -> bool:
        meta = self._meta(snapshot_id)
        return meta.expires_at is not None and now >= meta.expires_at

    # ---- internals ------------------------------------------------------------------------------------------
    def _meta_path(self, key: str) -> Path:
        return self.root / key / "meta.json"

    def _meta(self, snapshot_id: str) -> SnapshotMeta:
        path = self._meta_path(_key(snapshot_id))
        if not path.exists():
            raise errors.NotFound(f"snapshot {snapshot_id}")
        if path.stat().st_size > _MAX_META_BYTES:
            raise errors.SchemaFailure(f"snapshot {snapshot_id}: metadata file is too large")
        meta = SnapshotMeta.from_dict(_read_json(path))
        if meta.id != f"snapshot:{_key(snapshot_id)}":  # a copied folder must not pass as another snapshot
            raise errors.SchemaFailure("snapshot metadata names a different snapshot than the folder it is in")
        _assert_protection_intact(meta)
        return meta
