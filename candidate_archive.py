"""Store the exact native rule files from successful candidate comparisons."""

from contextlib import contextmanager, ExitStack
from copy import deepcopy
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
EVIDENCE_EXTENSIONS = {"markdown": "md", "json": "json"}


def rule_member(digest):
    return f"rules/{digest}.yml"


def content_member(digest, evidence_format):
    if evidence_format is None:
        return rule_member(digest)
    return f"evidence/{digest}.{EVIDENCE_EXTENSIONS[evidence_format]}"


def check_evidence_bytes(name, evidence_format, contents):
    if not isinstance(contents, bytes):
        raise ValueError(f"candidate {name!r} {evidence_format} evidence must be UTF-8 bytes")
    try:
        contents.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"candidate {name!r} {evidence_format} evidence is not valid UTF-8") from exc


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
    def __init__(self, archive, *, include_evidence=False):
        if archive.infolist():
            raise ValueError("passing rules writer requires an empty ZIP")
        self.archive = archive
        self.include_evidence = include_evidence
        self.candidates = {}
        self.baseline_rules = None
        self.members = set()
        self.finished = False

    def _store(self, contents, evidence_format=None):
        digest = hashlib.sha256(contents).hexdigest()
        member = content_member(digest, evidence_format)
        if member not in self.members:
            self.archive.writestr(stored_file(member), contents)
            self.members.add(member)
        return digest

    def _store_rules(self, rules, label):
        if not isinstance(rules, (list, tuple)) or not rules or not all(isinstance(rule, bytes) for rule in rules):
            raise ValueError(f"{label} requires a nonempty list of native rule files")
        return [self._store(rule) for rule in rules]

    def add_baseline(self, rules):
        if self.finished:
            raise ValueError("passing rules archive already finalized")
        if self.baseline_rules is not None:
            raise ValueError("passing rules archive already has a baseline")
        if type(self.include_evidence) is not bool:
            raise ValueError("version 3 passing rules archive requires boolean include_evidence")
        self.baseline_rules = self._store_rules(rules, "baseline")

    def add(self, name, rules, *, evidence=None):
        if self.finished:
            raise ValueError("passing rules archive already finalized")
        check_candidate_name(name)
        if name in self.candidates:
            raise ValueError(f"duplicate passing rules candidate {name!r}")
        if self.include_evidence:
            if not isinstance(evidence, dict) or evidence.keys() != EVIDENCE_EXTENSIONS.keys():
                raise ValueError(f"candidate {name!r} requires both markdown and json evidence")
            for evidence_format in EVIDENCE_EXTENSIONS:
                check_evidence_bytes(name, evidence_format, evidence[evidence_format])
        elif evidence is not None:
            raise ValueError("passing rules archive writer requires include_evidence=True to store evidence")

        row = {"name": name, "rules": self._store_rules(rules, f"candidate {name!r}")}
        if self.include_evidence:
            row["evidence"] = {fmt: self._store(evidence[fmt], fmt) for fmt in EVIDENCE_EXTENSIONS}
        self.candidates[name] = row

    def finish(self, gate, sweep=None):
        if self.finished:
            raise ValueError("passing rules archive already finalized")
        check_archive_options(gate, sweep)
        manifest = {"kind": KIND, "schema_version": 2 if self.include_evidence else 1,
                    "gate": gate, "candidates": list(self.candidates.values())}
        if self.baseline_rules is not None:
            manifest.update(schema_version=3, baseline_rules=self.baseline_rules, include_evidence=self.include_evidence)
        if sweep is not None:
            manifest["sweep"] = {"alertname": sweep["alertname"], "fields": sweep["fields"]}
        document = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8", "backslashreplace")
        if len(document) > MAX_MANIFEST_BYTES:
            raise ValueError("passing rules archive manifest exceeds 16 MiB")
        self.archive.writestr(stored_file(MANIFEST), document)
        self.finished = True


def check_rule_digests(digests, label):
    if (not isinstance(digests, list) or not digests
            or not all(isinstance(digest, str) and SHA256.fullmatch(digest) for digest in digests)):
        raise ValueError(f"{label} must contain lowercase SHA-256 digests")


def manifest_candidates(manifest):
    if (not isinstance(manifest, dict) or manifest.get("kind") != KIND
            or type(manifest.get("schema_version")) is not int or manifest["schema_version"] not in (1, 2, 3)):
        raise ValueError("expected a passing rules archive manifest with schema_version 1, 2 or 3")
    allowed = {"kind", "schema_version", "gate", "candidates", "sweep"}
    with_evidence = manifest["schema_version"] == 2
    if manifest["schema_version"] == 3:
        allowed.update(("baseline_rules", "include_evidence"))
        check_rule_digests(manifest.get("baseline_rules"), "baseline_rules")
        with_evidence = manifest.get("include_evidence")
        if type(with_evidence) is not bool:
            raise ValueError("version 3 passing rules archive requires boolean include_evidence")
    if set(manifest) - allowed:
        raise ValueError("passing rules archive manifest contains unknown fields")
    if "sweep" in manifest and manifest["sweep"] is None:
        raise ValueError("passing rules archive sweep must be an object")
    check_archive_options(manifest.get("gate"), manifest.get("sweep"))
    if not isinstance(manifest.get("candidates"), list):
        raise ValueError("passing rules archive candidates must be an array")
    candidates = {}
    fields = {"name", "rules", "evidence"} if with_evidence else {"name", "rules"}
    for number, row in enumerate(manifest["candidates"], 1):
        if not isinstance(row, dict) or row.keys() != fields:
            required = "name, rules and evidence" if with_evidence else "name and rules"
            raise ValueError(f"passing rules archive candidate {number} requires {required}")
        name, rules = row["name"], row["rules"]
        check_candidate_name(name)
        if name in candidates:
            raise ValueError(f"duplicate passing rules candidate {name!r}")
        check_rule_digests(rules, f"candidate {name!r} rules")
        # Read only the references validated here, even if a caller edits the public manifest.
        references = {"name": name, "rules": rules.copy()}
        if with_evidence:
            evidence = row["evidence"]
            if (not isinstance(evidence, dict) or evidence.keys() != EVIDENCE_EXTENSIONS.keys()
                    or not all(isinstance(digest, str) and SHA256.fullmatch(digest) for digest in evidence.values())):
                raise ValueError(f"candidate {name!r} evidence requires markdown and json lowercase SHA-256 digests")
            references["evidence"] = evidence.copy()
        candidates[name] = references
    return candidates


def select_candidate(candidates, name):
    if not candidates:
        raise ValueError("the archive contains no passing candidates to export")
    if name is None:
        if len(candidates) == 1:
            return candidates[0]
        raise ValueError("multiple candidates passed. Use --list to see their names, "
                         "then select one with --candidate NAME.")
    for candidate in candidates:
        if candidate["name"] == name:
            return candidate
    raise ValueError(f"no passing candidate named {name!r}. Use --list to see the recorded names.")


class CandidateArchive:
    def __init__(self, archive, manifest, candidates, description):
        self.manifest = manifest
        self._version = manifest["schema_version"]
        self._baseline_rules = tuple(manifest.get("baseline_rules", ()))
        self._has_evidence = manifest.get("include_evidence", self._version == 2)
        self._archive = archive
        self._candidates = candidates
        self._description = description

    def select_candidates(self, names=None):
        """Select exact names in recorded order without opening archived rules or evidence."""
        if not self._candidates:
            raise ValueError("the archive contains no passing candidates to replay")
        requested = set()
        if isinstance(names, str):
            names = (names,)
        for name in names or ():
            if not isinstance(name, str) or name not in self._candidates:
                raise ValueError(f"no passing candidate named {name!r}. "
                                 "Use export-candidate ARCHIVE --list to see the recorded names.")
            if name in requested:
                raise ValueError(f"duplicate --select-candidate {name!r}. Specify each recorded name once.")
            requested.add(name)
        return [deepcopy(row) for name, row in self._candidates.items() if not requested or name in requested]

    def _select(self, candidate):
        name = candidate.get("name") if isinstance(candidate, dict) else candidate
        if not isinstance(name, str) or name not in self._candidates:
            raise ValueError(f"unknown passing rules candidate {name!r}")
        return self._candidates[name]

    def _read_content(self, label, digest, evidence_format=None):
        member = content_member(digest, evidence_format)
        with zip_errors(f"{self._description}, {label}"):
            contents = read_member(self._archive, member, self._description)
        actual = hashlib.sha256(contents).hexdigest()
        if actual != digest:
            kind = f"{evidence_format} evidence" if evidence_format else "rule"
            raise ValueError(f"{label} {kind} SHA-256 mismatch: expected {digest}, actual {actual}")
        return contents

    def read_rules(self, candidate):
        row = self._select(candidate)
        for digest in row["rules"]:
            yield self._read_content(f"candidate {row['name']!r}", digest)

    def read_baseline_rules(self):
        if not self._baseline_rules:
            raise ValueError(f"this version {self._version} archive contains no baseline rules. "
                             "Use --diff --against RULE with local native files, or create an archive with "
                             "compare-candidates --export-passing FILE --include-baseline.")
        for digest in self._baseline_rules:
            yield self._read_content("baseline", digest)

    def require_evidence(self):
        if not self._has_evidence:
            raise ValueError(f"this version {self._version} archive contains no candidate evidence. Create an archive with "
                             "compare-candidates --export-passing FILE --include-evidence.")

    def read_evidence(self, candidate, format):
        self.require_evidence()
        if format not in ("markdown", "json"):
            raise ValueError("candidate evidence format must be markdown or json")
        row = self._select(candidate)
        contents = self._read_content(f"candidate {row['name']!r}", row["evidence"][format], format)
        check_evidence_bytes(row["name"], format, contents)
        return contents


@contextmanager
def open_candidate_archive(path):
    """Open a validated archive for reading a selected candidate's rules and evidence."""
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
            expected = {MANIFEST}
            expected.update(rule_member(digest) for digest in manifest.get("baseline_rules", ()))
            for row in candidates.values():
                expected.update(rule_member(digest) for digest in row["rules"])
                expected.update(content_member(digest, fmt) for fmt, digest in row.get("evidence", {}).items())
            if missing := expected - names:
                raise ValueError(f"passing rules archive is missing member {min(missing)!r}")
            if extra := names - expected:
                raise ValueError(f"unexpected passing rules archive member {min(extra)!r}")

        yield CandidateArchive(archive, manifest, candidates, description)


@contextmanager
def open_passing_rules(path):
    """Yield the manifest and a reader for a selected candidate in its original rule-file order."""
    with open_candidate_archive(path) as archive:
        yield archive.manifest, archive.read_rules
