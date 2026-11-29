import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZIP_STORED, ZipFile

from candidate_archive import PassingRulesWriter, open_candidate_archive
from fixture_archive import stored_file


ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demo"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))
SHARED = b"# shared\r\n"
BEFORE = b"# baseline\n"
AFTER = b"# candidate\n"
EVIDENCE = {"markdown": b"# Passed\n", "json": b'{"passed":true}\n'}


def digest(data):
    return hashlib.sha256(data).hexdigest()


class BaselineRuleArchiveTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.archive = self.root / "passing.zip"

    def test_ordered_baseline_and_candidate_share_members_but_keep_repeated_slots(self):
        baseline = [SHARED, BEFORE, SHARED]
        candidate = [AFTER, SHARED, AFTER]
        for evidence in (False, True):
            with self.subTest(evidence=evidence):
                with ZipFile(self.archive, "w") as archive:
                    writer = PassingRulesWriter(archive, include_evidence=evidence)
                    writer.add_baseline(baseline)
                    writer.add("ready", candidate, evidence=EVIDENCE if evidence else None)
                    writer.finish("regressions")
                with ZipFile(self.archive) as archive:
                    expected = ["manifest.json", *(f"rules/{digest(data)}.yml" for data in (SHARED, BEFORE, AFTER))]
                    if evidence:
                        expected.extend((f"evidence/{digest(EVIDENCE['json'])}.json",
                                         f"evidence/{digest(EVIDENCE['markdown'])}.md"))
                    self.assertCountEqual(archive.namelist(), expected)
                    self.assertTrue(all(member.compress_type == ZIP_STORED for member in archive.infolist()))
                with open_candidate_archive(self.archive) as source:
                    manifest = source.manifest
                    self.assertEqual(manifest["schema_version"], 3)
                    self.assertIs(manifest["include_evidence"], evidence)
                    self.assertEqual(manifest["baseline_rules"], list(map(digest, baseline)))
                    row, = manifest["candidates"]
                    self.assertEqual(row["rules"], list(map(digest, candidate)))
                    self.assertEqual("evidence" in row, evidence)
                    # Public metadata is editable; previously validated references control every member read.
                    manifest["baseline_rules"][:] = row["rules"]
                    manifest["include_evidence"] = not evidence
                    row["rules"].clear()
                    self.assertEqual(list(source.read_baseline_rules()), baseline)
                    self.assertEqual(list(source.read_rules(row)), candidate)
                    if evidence:
                        source.require_evidence()
                        for fmt, data in EVIDENCE.items():
                            self.assertEqual(source.read_evidence(row, fmt), data)
                    else:
                        with self.assertRaisesRegex(ValueError, "--include-evidence"):
                            source.require_evidence()
                        with self.assertRaisesRegex(ValueError, "--include-evidence"):
                            source.read_evidence(row, "json")

    def test_empty_result_keeps_baseline_in_both_evidence_modes(self):
        for evidence in (False, True):
            with self.subTest(evidence=evidence):
                with ZipFile(self.archive, "w") as archive:
                    writer = PassingRulesWriter(archive, include_evidence=evidence)
                    writer.add_baseline([BEFORE])
                    writer.finish("strict")
                with open_candidate_archive(self.archive) as source:
                    self.assertEqual(source.manifest["candidates"], [])
                    self.assertIs(source.manifest["include_evidence"], evidence)
                    self.assertEqual(list(source.read_baseline_rules()), [BEFORE])

    def test_writer_rejects_invalid_or_repeated_baseline_registration(self):
        with ZipFile(self.archive, "w") as archive:
            writer = PassingRulesWriter(archive)
            for invalid in ([], BEFORE, [BEFORE, "filename.yml"]):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    writer.add_baseline(invalid)
            writer.add_baseline([BEFORE])
            with self.assertRaises(ValueError):
                writer.add_baseline([AFTER])
            writer.finish("strict")
            with self.assertRaises(ValueError):
                writer.add_baseline([SHARED])
        with open_candidate_archive(self.archive) as source:
            self.assertEqual(list(source.read_baseline_rules()), [BEFORE])

    def test_opt_out_preserves_pre_baseline_archive_bytes_and_diagnoses_unavailable_baseline(self):
        # SHA-256s of these reproducible ZIPs from the v1/v2 writer before baseline support.
        legacy = {False: "bcdc38cb0e902919a2d0cc0eace8ff6c7bd415d3cf252527d5957570f931de46",
                  True: "8ccac2567a0f219abf98469140b01322126d14a1d6079176739761af3be8c5c4"}
        for evidence, expected in legacy.items():
            with self.subTest(evidence=evidence):
                with ZipFile(self.archive, "w") as archive:
                    writer = PassingRulesWriter(archive, include_evidence=evidence)
                    writer.add("ready", [SHARED, AFTER], evidence=EVIDENCE if evidence else None)
                    writer.finish("regressions")
                self.assertEqual(digest(self.archive.read_bytes()), expected)
                with open_candidate_archive(self.archive) as source:
                    self.assertEqual(source.manifest["schema_version"], 2 if evidence else 1)
                    with self.assertRaisesRegex(ValueError, "--include-baseline"):
                        list(source.read_baseline_rules())

    def test_v3_manifest_and_its_exact_referenced_members_must_agree(self):
        baseline_member = f"rules/{digest(BEFORE)}.yml"
        rule_member = f"rules/{digest(AFTER)}.yml"
        manifest = {"kind": "incident-to-promtool/passing-rules", "schema_version": 3, "gate": "strict",
                    "candidates": [{"name": "ready", "rules": [digest(AFTER)]}],
                    "baseline_rules": [digest(BEFORE)], "include_evidence": False}
        cases = [
            ("missing baseline list", {k: v for k, v in manifest.items() if k != "baseline_rules"}),
            ("missing evidence flag", {k: v for k, v in manifest.items() if k != "include_evidence"}),
            ("non-boolean evidence flag", {**manifest, "include_evidence": 0}),
            ("non-array baseline", {**manifest, "baseline_rules": digest(BEFORE)}),
            ("empty baseline", {**manifest, "baseline_rules": []}),
            ("uppercase digest", {**manifest, "baseline_rules": [digest(BEFORE).upper()]}),
            ("path as digest", {**manifest, "baseline_rules": [baseline_member]}),
            ("v3 fields on v1", {**manifest, "schema_version": 1}),
            ("v3 fields on v2", {**manifest, "schema_version": 2, "candidates": []}),
            ("absent candidate evidence", {**manifest, "include_evidence": True}),
            ("unrequested evidence", {**manifest, "candidates": [{**manifest["candidates"][0], "evidence": {}}]}),
        ]
        members = {baseline_member: BEFORE, rule_member: AFTER}
        inputs = [(label, invalid, members) for label, invalid in cases]
        inputs.extend((("missing baseline member", manifest, {rule_member: AFTER}),
                       ("unreferenced rule", manifest, {**members, f"rules/{digest(SHARED)}.yml": SHARED})))
        for label, data, payload in inputs:
            with self.subTest(label=label):
                with ZipFile(self.archive, "w") as archive:
                    archive.writestr(stored_file("manifest.json"), json.dumps(data))
                    for filename, contents in payload.items():
                        archive.writestr(stored_file(filename), contents)
                with self.assertRaises(ValueError), open_candidate_archive(self.archive):
                    pass

        # A normal ZIP CRC with the wrong file bytes must also fail a baseline read.
        with ZipFile(self.archive, "w") as archive:
            archive.writestr(stored_file("manifest.json"), json.dumps(manifest))
            archive.writestr(stored_file(baseline_member), SHARED)
            archive.writestr(stored_file(rule_member), AFTER)
        with open_candidate_archive(self.archive) as source:
            self.assertEqual(list(source.read_rules("ready")), [AFTER])
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                list(source.read_baseline_rules())

    @unittest.skipUnless(PROMTOOL and importlib.util.find_spec("yaml"), "requires promtool and PyYAML")
    def test_reexport_keeps_newly_evaluated_kubernetes_baseline_and_original_candidate_bytes(self):
        from kubernetes_rules import convert_manifests

        def cli(*args):
            run = subprocess.run([sys.executable, ROOT / "incident_to_promtool.py", *args], cwd=self.root,
                                 capture_output=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stderr.decode(errors="replace"))

        cli(DEMO / "demo.json", "--matrix", DEMO / "incident.matrix.json", "--output", "incident.yml")
        seed = self.root / "seed.zip"
        cli("compare-candidates", "incident.yml", "--before", DEMO / "before.rules.yml",
            "--candidate", "ready", DEMO / "after.rules.yml", "--promtool", PROMTOOL,
            "--export-passing", seed, "--include-baseline")
        original = seed.read_bytes()
        crd = self.root / "current.yml"
        crd.write_bytes((DEMO / "kubernetes" / "after.yml").read_bytes() + b"""---
apiVersion: monitoring.coreos.com/v1
kind: PrometheusRule
metadata: {name: recorder}
spec:
  groups:
    - name: accounting
      rules: [{record: payment_observed, expr: vector(1)}]
""")
        expected = convert_manifests([(crd.name, crd.read_bytes())])
        self.assertEqual(len(expected), 2)
        cli("compare-candidates", "incident.yml", "--before", crd, "--rule-format=kubernetes",
            "--from-passing", seed, "--promtool", PROMTOOL, "--include-baseline", "--include-evidence",
            "--export-passing", self.archive)
        self.assertEqual(seed.read_bytes(), original)
        with open_candidate_archive(seed) as training, open_candidate_archive(self.archive) as replay:
            self.assertEqual(list(training.read_baseline_rules()), [(DEMO / "before.rules.yml").read_bytes()])
            self.assertEqual(list(replay.read_baseline_rules()), expected)
            self.assertEqual(list(replay.read_rules("ready")), [(DEMO / "after.rules.yml").read_bytes()])
            self.assertTrue(json.loads(replay.read_evidence("ready", "json"))["gate"]["passed"])
