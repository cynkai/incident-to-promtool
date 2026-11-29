import hashlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from candidate_archive import PassingRulesWriter, open_passing_rules
from fixture_archive import stored_file
from incident_to_promtool import write_reports


class PassingRuleArchiveTests(unittest.TestCase):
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
