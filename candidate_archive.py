"""Store the exact native rule files from successful candidate comparisons."""

from contextlib import contextmanager, ExitStack
import hashlib
import json
import os
import re
from zipfile import ZipFile

from fixture_archive import MANIFEST, MAX_MANIFEST_BYTES, read_member, stored_archive_members, stored_file, zip_errors
from fixture_inputs import open_regular_input, reject_constant, unique_object


KIND = "incident-to-promtool/passing-rules"
SHA256 = re.compile(r"[0-9a-f]{64}")
NAME_CONTROLS = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")


def rule_member(digest):
    return f"rules/{digest}.yml"


def check_candidate_name(name):
    if not isinstance(name, str) or not name.strip() or NAME_CONTROLS.search(name):
        raise ValueError(f"invalid candidate name {name!r}: use a nonblank name without control characters or line breaks")


def check_archive_options(gate, sweep):
    if gate not in ("strict", "regressions"):
        raise ValueError("passing rules archive gate must be strict or regressions")
    if sweep is not None:
        if (not isinstance(sweep, dict) or set(sweep) != {"alertname", "fields"}
                or not isinstance(sweep["alertname"], str) or not sweep["alertname"].strip()
                or sweep["fields"] not in (["for"], ["keep_firing_for"], ["for", "keep_firing_for"])):
            raise ValueError("invalid passing rules archive sweep alertname or fields")


class PassingRulesWriter:
    def __init__(self, archive):
        if archive.infolist():
            raise ValueError("passing rules writer requires an empty ZIP")
        self.archive = archive
        self.candidates = {}
        self.digests = set()
        self.finished = False

    def add(self, name, rules):
        if self.finished:
            raise ValueError("passing rules archive already finalized")
        check_candidate_name(name)
        if name in self.candidates:
            raise ValueError(f"duplicate passing rules candidate {name!r}")
        if not isinstance(rules, (list, tuple)) or not rules or not all(isinstance(rule, bytes) for rule in rules):
            raise ValueError(f"candidate {name!r} requires a nonempty list of native rule files")
        digests = []
        for rule in rules:
            digest = hashlib.sha256(rule).hexdigest()
            if digest not in self.digests:
                self.archive.writestr(stored_file(rule_member(digest)), rule)
                self.digests.add(digest)
            digests.append(digest)
        self.candidates[name] = digests

    def finish(self, gate, sweep=None):
        if self.finished:
            raise ValueError("passing rules archive already finalized")
        check_archive_options(gate, sweep)
        manifest = {"kind": KIND, "schema_version": 1, "gate": gate,
                    "candidates": [{"name": name, "rules": rules} for name, rules in self.candidates.items()]}
        if sweep is not None:
            manifest["sweep"] = {"alertname": sweep["alertname"], "fields": sweep["fields"]}
        document = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8", "backslashreplace")
        if len(document) > MAX_MANIFEST_BYTES:
            raise ValueError("passing rules archive manifest exceeds 16 MiB")
        self.archive.writestr(stored_file(MANIFEST), document)
        self.finished = True


def manifest_candidates(manifest):
    if (not isinstance(manifest, dict) or manifest.get("kind") != KIND
            or type(manifest.get("schema_version")) is not int or manifest["schema_version"] != 1):
        raise ValueError("expected a passing rules archive manifest with schema_version 1")
    if set(manifest) - {"kind", "schema_version", "gate", "candidates", "sweep"}:
        raise ValueError("passing rules archive manifest contains unknown fields")
    if "sweep" in manifest and manifest["sweep"] is None:
        raise ValueError("passing rules archive sweep must be an object")
    check_archive_options(manifest.get("gate"), manifest.get("sweep"))
    if not isinstance(manifest.get("candidates"), list):
        raise ValueError("passing rules archive candidates must be an array")
    candidates = {}
    for number, row in enumerate(manifest["candidates"], 1):
        if not isinstance(row, dict) or set(row) != {"name", "rules"}:
            raise ValueError(f"passing rules archive candidate {number} requires name and rules")
        name, rules = row["name"], row["rules"]
        check_candidate_name(name)
        if name in candidates:
            raise ValueError(f"duplicate passing rules candidate {name!r}")
        if (not isinstance(rules, list) or not rules
                or not all(isinstance(digest, str) and SHA256.fullmatch(digest) for digest in rules)):
            raise ValueError(f"candidate {name!r} rules must contain lowercase SHA-256 digests")
        candidates[name] = tuple(rules)
    return candidates


@contextmanager
def open_passing_rules(path):
    """Yield the manifest and a reader for a selected candidate in its original rule-file order."""
    description = f"passing rules archive {str(path)!r}"
    with open_regular_input(path) as source, ExitStack() as stack:
        with zip_errors(description):
            archive = stack.enter_context(ZipFile(source))
            names = stored_archive_members(archive, os.fstat(source.fileno()).st_size, "passing rules archive")
            contents = read_member(archive, MANIFEST, description)
            try:
                manifest = json.loads(contents, object_pairs_hook=unique_object, parse_constant=reject_constant)
            except (ValueError, RecursionError) as exc:
                raise ValueError(f"invalid passing rules archive manifest JSON: {exc}") from exc
            candidates = manifest_candidates(manifest)
            expected = {rule_member(digest) for digests in candidates.values() for digest in digests}
            expected.add(MANIFEST)
            if missing := expected - names:
                raise ValueError(f"passing rules archive is missing member {min(missing)!r}")
            if extra := names - expected:
                raise ValueError(f"unexpected passing rules archive member {min(extra)!r}")

        def read_rules(candidate):
            name = candidate.get("name") if isinstance(candidate, dict) else candidate
            if not isinstance(name, str) or name not in candidates:
                raise ValueError(f"unknown passing rules candidate {name!r}")
            for digest in candidates[name]:
                with zip_errors(f"{description}, candidate {name!r}"):
                    rule = read_member(archive, rule_member(digest), description)
                actual = hashlib.sha256(rule).hexdigest()
                if actual != digest:
                    raise ValueError(f"candidate {name!r} rule SHA-256 mismatch: expected {digest}, actual {actual}")
                yield rule

        yield manifest, read_rules
