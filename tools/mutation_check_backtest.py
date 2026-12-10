"""Mutation check for P2.3 to P2.5: weaken one protection at a time in snapshot.py, guardrails.py or backtest.py, run
the tests for them, and require that the tests FAIL. A surviving mutation means a protection has no test.

The mutations are applied to a TEMPORARY COPY of the repository, so the real files are never edited, even if this
script is killed. Usage: python tools/mutation_check_backtest.py
"""
# ruff: noqa: E501  (mutation patterns are long source lines)
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SNAP, GUARD, BT = "services/rules/snapshot.py", "services/rules/guardrails.py", "services/rules/backtest.py"
TESTS = ["tests/unit/test_snapshot_pin.py", "tests/unit/test_snapshot_store.py", "tests/unit/test_guardrails.py", "tests/unit/test_backtest.py"]

# (file, old text, new text, what the weakening does)
# Not listed: a non-bool `synthetic` is refused twice (the type check in SnapshotMeta and the `is True` protection guard),
# so removing either alone changes nothing a test can see; test_snapshot_pin.py proves the combined behaviour.
MUTATIONS = [
    (SNAP, 'if masking == "none" and not synthetic:', "if False:", "real data may be stored unmasked"),
    (SNAP, "or len(masking_key) < _MIN_KEY_BYTES", "or False", "a weak masking key is accepted"),
    (SNAP, "r[n] = _token(masking_key, n, r[n])", "r[n] = r[n]", "identifiers are not masked"),
    (SNAP, "if content_hash(table) != meta.hash:", "if False:", "a changed file is not detected"),
    (SNAP, 'if len({r["txn.id"] for r in rows}) != len(rows):', "if False:", "duplicate row ids are accepted"),
    (SNAP, 'rows.sort(key=lambda r: (r["txn.ts"], r["txn.id"]))', "pass", "the hash depends on input order"),
    (SNAP, "if isinstance(v, (float, bool)) or not isinstance(v, (Decimal, str, int)):", "if False:",
     "float amounts accepted"),
    (SNAP, "or not v.isascii():", ":", "non-ASCII strings accepted"),
    (SNAP, "return meta.expires_at is not None and now >= meta.expires_at", "return False", "snapshots never expire"),
    (SNAP, "if not f.nullable:", "if False:", "a null in a required field is accepted"),
    (GUARD, "config.volume_multiple * baseline_fires", "config.volume_multiple * baseline_fires * 2",
     "volume threshold doubled"),
    (GUARD, "Decimal(fires) > config.volume_multiple", "Decimal(fires) >= config.volume_multiple",
     "volume boundary is inclusive"),
    (GUARD, "if s.records < config.min_segment_records:", "if False:", "tiny segments are judged"),
    (GUARD, "Decimal(s.fires) * records > config.segment_skew", "Decimal(s.fires) * records >= config.segment_skew",
     "segment boundary is inclusive"),
    (GUARD, 'need.add("customer.segment")', "pass", "segment scope field not required"),
    (GUARD, 'need.add("txn.channel")', "pass", "channel scope field not required"),
    (GUARD, 'need.add("txn.currency")', "pass", "currency scope field not required"),
    (GUARD, "need.update(rule.aggregate.group_by)", "pass", "group_by fields not required"),
    (GUARD, "need.add(rule.aggregate.field)", "pass", "aggregate field not required"),
    (GUARD, "if fires == 0:", "if False:", "zero-fire rules are not flagged"),
    (GUARD, "if records == 0:", "if False:", "empty snapshots are not flagged"),
    (BT, "if rule_hash(rule) != ref.rule_hash:", "if False:", "a rule that differs from its pinned hash is run"),
    (BT, "if sql_res != py_res:", "if False:", "evaluator disagreement is ignored"),
    (BT, 'assert_backtestable(needed, meta["fields"])', "pass", "missing fields are not detected"),
    (BT, "needed = set(required_fields(compiled)) | (set(required_fields(compiled_cur)) if compiled_cur else set())",
     "needed = set(required_fields(compiled))", "the current rule's fields are not checked"),
    (BT, 'where = "n.fires AND NOT COALESCE(c.fires, FALSE)" if has_current else "n.fires"',
     'where = "n.fires"', "alerts the current rule already raises count as new"),
    (BT, "t.txn_amount DESC NULLS LAST, n.txn_id", "t.txn_amount ASC NULLS LAST, n.txn_id", "samples are the smallest"),
    (BT, 'label = max(Label.INTERNAL, Label.parse(meta["label"]))', "label = Label.INTERNAL",
     "the report does not inherit a higher data label"),
    (BT, "fires_delta=fires - cur_fires", "fires_delta=cur_fires - fires", "delta has the wrong sign"),
    (BT, "if self.audit is not None:", "if False:", "no audit event"),
    (BT, '_SAMPLE_FIELDS = {"type": "txn.type",', '_SAMPLE_FIELDS = {"customer_id": "customer_id", "type": "txn.type",',
     "sample alerts show the customer"),
    (BT, "digest = result_hash_of(build(_PLACEHOLDER_ID, _PLACEHOLDER_HASH))",
     "digest = result_hash_of(build(_PLACEHOLDER_ID, _PLACEHOLDER_HASH)).replace('a', 'b')",
     "the result hash does not match the content"),
    (BT, "con.execute(f\"CREATE TEMP TABLE {name} AS {compile_to_sql(compiled)}\")",
     "con.execute(f\"CREATE TEMP TABLE {name} AS {compile_to_sql(compiled)}\".replace('>=', '>'))",
     "the SQL is altered after compilation"),
    (BT, "assert_no_masked_identifier_tests(c, meta[\"masked_fields\"])", "pass", "a rule testing a masked id runs"),
    (BT, "flags = sorted({*flags, NOT_CROSS_CHECKED})", "pass", "an unchecked result is not flagged"),
    (BT, "rounding=ROUND_HALF_EVEN)", "rounding=ROUND_DOWN)", "rates are rounded differently"),
    (SNAP, "label=max(floor, label if label is not None else floor)", "label=label if label is not None else floor",
     "the RESTRICTED label floor is lost"),
    (SNAP, "if keep == have:", "if True:", "a conflicting re-create is silently accepted"),
    (SNAP, "if stored != meta_hash(d):", "if False:", "an edited meta.json is not detected"),
    (SNAP, "if not table.schema.equals(arrow_schema(meta.fields)):", "if False:", "a changed schema is not detected"),
    (SNAP, "if table.num_rows != meta.records:", "if False:", "a changed row count is not detected"),
    (SNAP, "if (meta.label < Label.RESTRICTED or meta.masking != \"pseudonymised\"", "if (False or meta.masking != \"pseudonymised\"", "edited real-data metadata may drop the RESTRICTED label"),
    (SNAP, "or meta.masking != \"pseudonymised\" or set(meta.masked_fields) != expected", "or set(meta.masked_fields) != expected", "edited real-data metadata may drop the masking"),
    (SNAP, "or set(meta.masked_fields) != expected\n            or not meta.masking_key_id):", "\n            or not meta.masking_key_id):", "edited real-data metadata may unmask identifiers"),
    (SNAP, "_NOT_HASHED = (\"created_at\", \"meta_hash\")", "_NOT_HASHED = (\"created_at\", \"expires_at\", \"meta_hash\", \"extra\")", "retention and extras are outside the meta hash"),
    (SNAP, "if path.stat().st_size > _MAX_META_BYTES:", "if False:", "a huge meta.json is read"),
    (SNAP, "if len(snapshot_id) > 2 * _MAX_ID_CHARS:", "if False:", "an overlong id is parsed and echoed"),
    (SNAP, "except (KeyError, TypeError, ValueError, AttributeError) as e:", "except ZeroDivisionError as e:", "an edited meta.json with a foreign or missing key crashes"),
    (BT, "\"enable_external_access\": False", "\"enable_external_access\": True", "the backtest database can read files"),
    (BT, "con.execute(\"SET lock_configuration = true\")", "pass", "the sandbox settings can be changed again"),
    (BT, "if work > self.cross_check_max_work:", "if False:", "an unaffordable cross-check is not refused"),
    (BT, "if work > self.cross_check_max_work:", "if work >= self.cross_check_max_work:", "work limit off by one"),
    (BT, "steps, largest = con.execute(\n                f\"SELECT coalesce(sum(n * n), 0)", "steps, largest = con.execute(\n                f\"SELECT coalesce(sum(n), 0)", "group cost counted linearly, not squared"),
    (BT, "work += records", "work += 0", "a flat rule costs nothing"),
    (BT, "self._assert_cross_check_affordable(con, records, compiled, compiled_cur)", "self._assert_cross_check_affordable(con, records, compiled)", "the current rule's cost is ignored"),
    (BT, "            if cross_checked:\n                self._assert", "            if True:\n                self._assert", "the work limit applies even when the cross-check is off"),
    (BT, "|{c.min_segment_records}|{self.cross_check_max_records}\".encode())", "|{c.min_segment_records}\".encode())", "the cross-check limit is not pinned in the engine version"),
    (BT, "meta_obj, table = self.snapshots.load_full_verified(snapshot_id)", "meta_obj, table = self.snapshots.load_full_verified(snapshot_id); self.snapshots.meta(snapshot_id)", "the metadata is read twice per run"),
    (BT, "if meta_obj.expires_at is not None and self._clock() >= meta_obj.expires_at:", "if False:", "expired snapshots are used (single-read path)"),
    (BT, "        if ((pin.snapshot_hash, pin.label, pin.synthetic, pin.expires_at)\n                != (meta.hash, meta.label, meta.synthetic, meta.expires_at)):", "        if False:", "metadata that disagrees with the registry pin is accepted"),
    (BT, "        except errors.NotFound:\n            raise errors.PolicyViolation(f\"snapshot {meta.id} has no pin", "        except errors.NotFound:\n            return\n            raise errors.PolicyViolation(f\"snapshot {meta.id} has no pin", "an unpinned snapshot is accepted"),
    (SNAP, "and self.masking in MASKING_LEVELS", "and True", "an unknown masking level passes the type check"),
    (SNAP, "    except (ValueError, UnicodeDecodeError, RecursionError) as e:  # not JSON, not text, or nested too deeply", "    except ZeroDivisionError as e:  # x", "a non-JSON meta.json escapes the error taxonomy"),
    (SNAP, "        if not isinstance(d, dict):\n            raise errors.SchemaFailure(\"snapshot metadata is not a JSON object\")", "        pass", "a JSON list as meta.json escapes the error taxonomy"),
    (BT, "if not (self.allow_unpinned_synthetic and meta.synthetic):", "if not meta.synthetic:", "a run without a registry trusts the synthetic claim"),
    (BT, "if not (self.allow_unpinned_synthetic and meta.synthetic):", "if False:", "a run without a registry is allowed for any data"),
    (SNAP, '        if meta.id != f"snapshot:{_key(snapshot_id)}":', "        if False:", "a copied snapshot folder passes as another snapshot"),
    (SNAP, "except (ValueError, UnicodeDecodeError, RecursionError) as e:", "except (ValueError, UnicodeDecodeError) as e:", "deeply nested meta.json escapes the error taxonomy"),
    (SNAP, "and self.created_at.tzinfo is not None", "and True", "a naive created_at passes the type check"),
    (SNAP, "(self.expires_at is None or self.expires_at.tzinfo is not None)", "True", "a naive expires_at passes the type check"),
    (SNAP, "_HASH_RE.fullmatch(self.hash) is not None", "True", "a malformed content hash passes the type check"),
    (BT, "((pin.snapshot_hash, pin.label, pin.synthetic, pin.expires_at)\n                != (meta.hash, meta.label, meta.synthetic, meta.expires_at))", "((pin.snapshot_hash, pin.label, pin.expires_at)\n                != (meta.hash, meta.label, meta.expires_at))", "the synthetic flag is not compared with the pin"),
    (BT, "((pin.snapshot_hash, pin.label, pin.synthetic, pin.expires_at)\n                != (meta.hash, meta.label, meta.synthetic, meta.expires_at))", "((pin.snapshot_hash, pin.synthetic, pin.expires_at)\n                != (meta.hash, meta.synthetic, meta.expires_at))", "the label is not compared with the pin"),
    (BT, "((pin.snapshot_hash, pin.label, pin.synthetic, pin.expires_at)\n                != (meta.hash, meta.label, meta.synthetic, meta.expires_at))", "((pin.label, pin.synthetic, pin.expires_at)\n                != (meta.label, meta.synthetic, meta.expires_at))", "the snapshot hash is not compared with the pin"),
    (BT, "((pin.snapshot_hash, pin.label, pin.synthetic, pin.expires_at)\n                != (meta.hash, meta.label, meta.synthetic, meta.expires_at))", "((pin.snapshot_hash, pin.label, pin.synthetic)\n                != (meta.hash, meta.label, meta.synthetic))", "the expiry is not compared with the pin"),
    (SNAP, "except InvalidOperation as e:", "except ZeroDivisionError as e:", "a non-numeric amount string crashes outside the error taxonomy"),
]


def run_tests(cwd: Path) -> int:
    cmd = [sys.executable, "-m", "pytest", *TESTS, "-q", "-x", "-p", "no:cacheprovider"]
    try:
        return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=240).returncode
    except subprocess.TimeoutExpired:
        return 1  # a hang counts as a failure


def main() -> int:
    caught = survived = 0
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "repo"
        shutil.copytree(ROOT, work, ignore=shutil.ignore_patterns(
            ".git", "__pycache__", "*.egg-info", ".venv", "venv", ".pytest_cache", ".ruff_cache", "node_modules"))
        if run_tests(work) != 0:
            print("baseline tests do not pass; fix that first")
            return 2
        for rel, old, new, what in MUTATIONS:
            path = work / rel
            original = (ROOT / rel).read_text()
            if original.count(old) != 1:
                print(f"SKIPPED (pattern not found exactly once in {rel}): {what}")
                survived += 1
                continue
            path.write_text(original.replace(old, new))
            failed = run_tests(work) != 0
            path.write_text(original)
            print(("caught   " if failed else "SURVIVED ") + what)
            caught += failed
            survived += not failed
    print(f"{caught}/{caught + survived} caught")
    return 0 if survived == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
