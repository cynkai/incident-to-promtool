"""Record working-tree replay inputs and compare their bytes with a previous run."""

from collections import Counter
from contextlib import contextmanager
import hashlib
from itertools import chain
import json
import os
from pathlib import Path
import re
import stat


ROLE_TAGS = {"fixture": b"F", "capture_summary": b"S", "timeline_policy": b"P"}
SHA256_HEX = re.compile(r"[0-9a-fA-F]{64}")
DRIFT_LIMIT = 10


@contextmanager
def open_regular_input(path):
    """Open an explicit local path, rejecting special files without waiting on FIFOs."""
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    descriptor = os.open(path, flags)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise OSError("not a regular file")
        with os.fdopen(descriptor, "rb", closefd=False) as source:
            yield source
    finally:
        os.close(descriptor)


def checked_sha256(value, label):
    if not isinstance(value, str) or not SHA256_HEX.fullmatch(value):
        raise ValueError(f"{label} must be a 64-digit hexadecimal SHA-256")
    return value.lower()


class InputInventory:
    def __init__(self):
        self.files = []
        self._errors = {}

    def add(self, role, path, sha256):
        if not isinstance(role, str) or role not in ROLE_TAGS:
            raise ValueError("role must be fixture, capture_summary or timeline_policy")
        if isinstance(path, Path):
            path = str(path)
        if not isinstance(path, str) or not path or "\0" in path:
            raise ValueError("path must be a nonempty string without NUL")
        digest = checked_sha256(sha256, "sha256") if sha256 is not None else None
        self.files.append({"role": role, "path": path, "sha256": digest})

    def unreadable(self, role, path, exc):
        self.add(role, path, None)
        reason = exc.strerror if isinstance(exc, OSError) else None
        status = "missing" if isinstance(exc, FileNotFoundError) else "unreadable"
        self._errors[len(self.files) - 1] = (status, reason or str(exc) or type(exc).__name__)

    def sha256(self):
        digest = hashlib.sha256()
        for row in self.files:
            if row["sha256"] is None:
                return None
            digest.update(ROLE_TAGS[row["role"]] + bytes.fromhex(row["sha256"]))
        return digest.hexdigest()

    def _slots(self):
        ordinals = Counter()
        slots = {}
        for index, row in enumerate(self.files):
            role = row["role"]
            ordinals[role] += 1
            slots[role, ordinals[role]] = (row, self._errors.get(index))
        return slots


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON object key")
    return result


def reject_constant(_):
    raise ValueError("non-finite JSON number")


def read_input_manifest(source):
    """Read inventory metadata from an open report stream. Its paths are labels."""
    try:
        report = json.load(source, object_pairs_hook=unique_object, parse_constant=reject_constant)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"fixture input manifest must contain valid JSON: {exc}") from exc
    return inventory_from_report(report)


def inventory_from_report(report):
    """Validate per-file inventory entries and their aggregate digest in a parsed report."""
    if not isinstance(report, dict):
        raise ValueError("fixture input manifest must contain a JSON object")
    if "fixture_inputs" not in report:
        tip = ("Use the recorded fixture_inputs_sha256 with compare --fixture-inputs-sha256=HEX."
               if "fixture_inputs_sha256" in report else
               "Record a working-tree comparison with --fixture-inputs-sha256=record --json-report FILE.")
        raise ValueError("fixture input manifest has no per-file fixture_inputs inventory. " + tip)
    rows = report["fixture_inputs"]
    if not isinstance(rows, list) or not rows:
        raise ValueError("fixture_inputs must be a nonempty array of input files")
    expected = checked_sha256(report.get("fixture_inputs_sha256"), "fixture_inputs_sha256")
    inventory = InputInventory()
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict) or row.get("sha256") is None:
            raise ValueError(f"fixture_inputs entry {index} requires role, path and sha256")
        try:
            inventory.add(row.get("role"), row.get("path"), row["sha256"])
        except ValueError as exc:
            raise ValueError(f"fixture_inputs entry {index}: {exc}") from exc

    roles = [row["role"] for row in inventory.files]
    if roles[-1] == "timeline_policy":
        roles.pop()
    group = ["fixture", "capture_summary"] if "capture_summary" in roles else ["fixture"]
    if not roles or roles != group * roles.count("fixture"):
        raise ValueError("invalid fixture_inputs role order: capture_summary entries must follow every fixture "
                         "when present, with at most one timeline_policy after the fixtures")
    if inventory.sha256() != expected:
        raise ValueError("fixture_inputs_sha256 does not match the aggregate of the fixture_inputs entries")
    return inventory


def describe_drift(expected, actual):
    """Compare by role and ordinal. The local checkout may have different filenames."""
    expected_hash = expected.sha256()
    actual_hash = actual.sha256()
    if expected_hash is not None and expected_hash == actual_hash:
        return ""
    details = []
    recorded = expected._slots()
    local = actual._slots()
    differences = 0
    for slot in chain(recorded, (key for key in local if key not in recorded)):
        previous, _ = recorded.get(slot, (None, None))
        current, error = local.get(slot, (None, None))
        if previous and current and previous["sha256"] is not None and previous["sha256"] == current["sha256"]:
            continue
        differences += 1
        if differences > DRIFT_LIMIT:
            continue
        role, ordinal = slot
        label = f"{role.replace('_', ' ')} #{ordinal}"
        if current is None:
            details.append(f"  missing {label} {previous['path']!r} (not supplied): "
                           f"expected {previous['sha256']}, actual unavailable")
            continue
        actual_file = current["sha256"] or "unavailable"
        if error:
            actual_file += f" ({error[1]!r})"
        if previous is None:
            details.append(f"  extra {label} {current['path']!r}: expected none, actual {actual_file}")
            continue
        status = error[0] if error else "changed"
        label += f" {current['path']!r}"
        if previous["path"] != current["path"]:
            label += f" (recorded {previous['path']!r})"
        details.append(f"  {status} {label}: expected {previous['sha256']}, actual {actual_file}")
    if not differences:
        details.append("  The input roles appear in a different order.")
    elif differences > DRIFT_LIMIT:
        details.append(f"  {differences - DRIFT_LIMIT} additional differing inputs omitted.")
    header = f"fixture inputs SHA-256 mismatch: expected {expected_hash or 'unavailable'}, actual {actual_hash or 'unavailable'}"
    return "\n".join([header, *details])
