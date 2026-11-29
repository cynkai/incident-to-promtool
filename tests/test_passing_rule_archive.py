import hashlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from candidate_archive import PassingRulesWriter, open_candidate_archive, open_passing_rules
from fixture_archive import stored_file
from incident_to_promtool import write_reports


class PassingRuleArchiveTests(unittest.TestCase):
    def test_replay_selection_uses_exact_names_and_manifest_order_without_reading_payloads(self):
        names = ["region/a", "Region/A", "../한글 "]
        with TemporaryDirectory() as directory:
            path = Path(directory) / "passing.zip"
            for with_evidence in (False, True):
                with self.subTest(with_evidence=with_evidence):
                    evidence = {"markdown": b"# review", "json": b"{}"} if with_evidence else None
                    with ZipFile(path, "w") as archive:
                        writer = PassingRulesWriter(archive, include_evidence=with_evidence)
                        for name in names:
                            writer.add(name, [f"# {name}\n".encode()], evidence=evidence)
                        writer.finish("strict")
                    with open_candidate_archive(path) as archive:
                        with patch.object(ZipFile, "open", side_effect=AssertionError("selection opened a member")):
                            self.assertEqual(archive.select_candidates(), archive.manifest["candidates"])
                            selected = archive.select_candidates([names[2], names[0]])
                            self.assertEqual([row["name"] for row in selected], [names[0], names[2]])
                            with self.assertRaisesRegex(ValueError, "duplicate --select-candidate"):
                                archive.select_candidates([names[0], names[0]])
                            with self.assertRaisesRegex(ValueError, "--list"):
                                archive.select_candidates([names[0], names[2].rstrip()])
                        selected[0]["rules"].clear()
                        self.assertEqual(list(archive.read_rules(selected[0])), [b"# region/a\n"])
                        self.assertEqual(archive.select_candidates([names[0]]), archive.manifest["candidates"][:1])

    def test_replay_selection_rejects_empty_archives(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "empty.zip"
            with ZipFile(path, "w") as archive:
                PassingRulesWriter(archive).finish("regressions")
            with open_candidate_archive(path) as archive, self.assertRaisesRegex(ValueError, "no passing candidates"):
                archive.select_candidates()

    def test_evidence_archive_preserves_exact_bytes_and_shares_identical_members(self):
        # Different candidates can produce identical diagnostics or even the same rule bytes.
        rule = b"groups: []\n"
        docs = {"markdown": "경보 — 2m\r\n".encode(), "json": b'{"schema_version":1}\n'}
        other = {**docs, "markdown": b"Different timing\n"}
        pairs = [("one", docs), ("two", docs), ("three", other)]
        with TemporaryDirectory() as directory:
            paths = [Path(directory) / name for name in ("first.zip", "second.zip")]
            for path in paths:
                with ZipFile(path, "w") as archive:
                    writer = PassingRulesWriter(archive, include_evidence=True)
                    for name, evidence in pairs:
                        writer.add(name, [rule], evidence=evidence)
                    writer.finish("strict")
            self.assertEqual(paths[0].read_bytes(), paths[1].read_bytes())
            with ZipFile(paths[0]) as archive:
                self.assertEqual(len(archive.namelist()), 5)  # one rule, three reports and the manifest
            with open_candidate_archive(paths[0]) as archive:
                self.assertEqual(archive.manifest["schema_version"], 2)
                for row, (name, evidence) in zip(archive.manifest["candidates"], pairs, strict=True):
                    self.assertEqual(row["name"], name)
                    self.assertEqual(list(archive.read_rules(row)), [rule])
                    for fmt, content in evidence.items():
                        self.assertEqual(row["evidence"][fmt], hashlib.sha256(content).hexdigest())
                        self.assertEqual(archive.read_evidence(row, fmt), content)

    def test_empty_evidence_archives_are_valid_and_candidates_require_both_reports(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "passing.zip"
            with ZipFile(path, "w") as archive:
                writer = PassingRulesWriter(archive, include_evidence=True)
                writer.finish("strict")
            with open_candidate_archive(path) as archive:
                self.assertEqual((archive.manifest["schema_version"], archive.manifest["candidates"]), (2, []))
            for evidence in (None, {}, {"json": b"{}"}, {"json": b"{}", "markdown": b"\xff"}):
                with self.subTest(evidence=evidence), ZipFile(path, "w") as archive:
                    writer = PassingRulesWriter(archive, include_evidence=True)
                    with self.assertRaises(ValueError):
                        writer.add("incomplete", [b"groups: []"], evidence=evidence)

    def test_missing_evidence_member_and_cross_version_manifest_mismatch_are_rejected(self):
        with TemporaryDirectory() as directory:
            original = Path(directory) / "complete.zip"
            malformed = Path(directory) / "malformed.zip"
            with ZipFile(original, "w") as archive:
                writer = PassingRulesWriter(archive, include_evidence=True)
                writer.add("fast", [b"groups: []"], evidence={"markdown": b"Passed", "json": b"{}"})
                writer.finish("strict")
            with ZipFile(original) as source:
                entries = {name: source.read(name) for name in source.namelist()}
            for fault in ("missing-report", "v1-with-evidence", "v2-without-evidence"):
                with self.subTest(fault=fault), ZipFile(malformed, "w") as archive:
                    files = dict(entries)
                    manifest = json.loads(files["manifest.json"])
                    if fault == "missing-report":
                        files.pop(next(name for name in files if name.endswith(".md")))
                    elif fault == "v1-with-evidence":
                        manifest["schema_version"] = 1
                    else:
                        del manifest["candidates"][0]["evidence"]
                    files["manifest.json"] = json.dumps(manifest).encode()
                    for name, content in files.items():
                        archive.writestr(stored_file(name), content)
                with self.subTest(fault=fault), self.assertRaises(ValueError), open_candidate_archive(malformed):
                    pass

    def test_occupied_archive_at_publication_rolls_back_both_reports(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            staged, destination = root / "temporary.zip", root / "passing.zip"
            staged.write_bytes(b"new ZIP")
            destination.write_bytes(b"other run")
            with self.assertRaisesRegex(ValueError, "already exists"):
                write_reports({}, root / "review.json", root / "review.xml", b"<testsuites/>",
                              staged_outputs=(("passing rules archive", destination, staged),))
            self.assertCountEqual(root.iterdir(), [staged, destination])
            self.assertEqual(destination.read_bytes(), b"other run")

    def test_archive_is_reproducible_and_preserves_per_candidate_file_order(self):
        documents = (b"# shared\r\ngroups: []\r\n", b'{"groups": []}\n')
        candidates = [("region/a", documents), ("region/b", tuple(reversed(documents)))]
        archives = []
        for _ in range(2):
            stream = io.BytesIO()
            with ZipFile(stream, "w") as archive:
                writer = PassingRulesWriter(archive)
                for name, rules in candidates:
                    writer.add(name, rules)
                writer.finish("strict")
            archives.append(stream.getvalue())
        self.assertEqual(archives[0], archives[1])

        with TemporaryDirectory() as directory:
            path = Path(directory) / "rules.zip"
            path.write_bytes(archives[0])
            with ZipFile(path) as archive:
                members = ["manifest.json", *(f"rules/{hashlib.sha256(data).hexdigest()}.yml" for data in documents)]
                self.assertCountEqual(archive.namelist(), members)
            with open_passing_rules(path) as (manifest, read_rules):
                observed = [(row["name"], tuple(read_rules(row))) for row in manifest["candidates"]]
                self.assertEqual(observed, candidates)

    def test_manifest_requires_an_unambiguous_selection_and_known_rule_contents(self):
        data = b"groups: []\n"
        digest = hashlib.sha256(data).hexdigest()
        candidate = {"name": "fast", "rules": [digest]}
        valid = {"kind": "incident-to-promtool/passing-rules", "schema_version": 1,
                 "gate": "strict", "candidates": [candidate]}
        invalid = [
            {**valid, "kind": "input-rules"},
            {**valid, "schema_version": True},
            {**valid, "gate": "unspecified"},
            {**valid, "candidates": [candidate, candidate]},
            {**valid, "candidates": [{"name": "empty", "rules": []}]},
            {**valid, "candidates": [{"name": "missing", "rules": ["a" * 64]}]},
        ]
        with TemporaryDirectory() as directory:
            path = Path(directory) / "rules.zip"
            for manifest in invalid:
                with self.subTest(manifest=manifest):
                    with ZipFile(path, "w") as archive:
                        archive.writestr(stored_file("manifest.json"), json.dumps(manifest))
                        archive.writestr(stored_file(f"rules/{digest}.yml"), data)
                    with self.assertRaises(ValueError), open_passing_rules(path):
                        pass
