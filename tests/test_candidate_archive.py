import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "incident_to_promtool.py"
DEMO = ROOT / "demo"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))
FIXTURE, SUMMARY, POLICY = "captures/payment.test.yml", "capture summary.json", "timing policy.json"
BASELINE, REVISED = DEMO / "before.rules.yml", DEMO / "after.rules.yml"
SHARED = (FIXTURE, "--before", BASELINE, "--capture-summary", SUMMARY, "--timeline-policy", POLICY)


def cli(directory, *args, status=0):
    result = subprocess.run([sys.executable, CLI, *args], cwd=directory, capture_output=True, text=True, timeout=30)
    if result.returncode != status:
        raise AssertionError(f"expected exit {status}, got {result.returncode}\n{result.stdout}\n{result.stderr}")
    return result


@unittest.skipUnless(PROMTOOL, "promtool is required for archive replay")
class CandidateArchiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.artifacts = Path(directory.name)
        originals = cls.artifacts / "working tree"
        (originals / FIXTURE).parent.mkdir(parents=True)
        generated = cli(originals, DEMO / "demo.json", "--matrix", DEMO / "incident.matrix.json",
                        "--output", FIXTURE, "--summary-format=json")
        (originals / SUMMARY).write_text(generated.stdout, encoding="utf-8")
        shutil.copyfile(DEMO / "timing.policy.json", originals / POLICY)

        cls.manifest = cls.artifacts / "review.json"
        cls.archive = cls.artifacts / "fixture inputs.zip"
        cls.expected = {}
        for name, rules, status in (("fast", REVISED, 0), ("slow", BASELINE, 1)):
            output = cls.manifest if name == "fast" else cls.artifacts / "slow.json"
            cli(originals, "compare", *SHARED, "--after", rules, "--fixture-inputs-sha256=record",
                "--promtool", PROMTOOL, "--json-report", output, status=status)
            cls.expected[name] = json.loads(output.read_bytes())
        cli(cls.artifacts, "pack-inputs", cls.manifest, "--base-dir", originals, "--output", cls.archive)
        shutil.rmtree(originals)

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.output = Path(directory.name)
        self.checkout = self.output / "empty checkout"
        self.checkout.mkdir()
        self.report = self.output / "candidates.json"
        self.junit = self.output / "candidates.xml"
        self.command = [
            "compare-candidates", *SHARED, "--candidate", "fast", REVISED, "--candidate", "slow", BASELINE,
            "--fixture-inputs-archive", self.archive, "--json-report", self.report, "--junit-report", self.junit,
        ]

    def test_packed_inputs_match_both_independent_comparisons_after_the_sources_are_removed(self):
        cli(self.checkout, *self.command, "--fixture-inputs-manifest", self.manifest, "--promtool", PROMTOOL, status=1)
        matrix = json.loads(self.report.read_bytes())
        self.assertFalse(matrix["passed"])
        self.assertEqual([(row["name"], row["passed"]) for row in matrix["candidates"]], [("fast", True), ("slow", False)])
        digest = self.expected["fast"]["fixture_inputs_sha256"]
        for row in matrix["candidates"]:
            with self.subTest(candidate=row["name"]):
                comparison = row["comparison"]
                self.assertEqual(comparison, self.expected[row["name"]])
                self.assertEqual(comparison["fixture_inputs_sha256"], digest)
                self.assertEqual([(item["role"], item["path"]) for item in comparison["fixture_inputs"]], [
                    ("fixture", FIXTURE), ("capture_summary", SUMMARY), ("timeline_policy", POLICY),
                ])
                self.assertEqual(comparison["timeline_policy"]["passed"], row["passed"])
        self.assertTrue(self.junit.is_file())
        # The combined report is also an input manifest for the next ordinary comparison.
        replay = self.output / "replay.json"
        cli(self.checkout, "compare", *SHARED, "--after", REVISED, "--fixture-inputs-archive", self.archive,
            "--fixture-inputs-manifest", self.report, "--promtool", PROMTOOL, "--json-report", replay)
        self.assertEqual(json.loads(replay.read_bytes()), self.expected["fast"])
        self.assertEqual(list(self.checkout.iterdir()), [])

    def test_external_digest_mismatch_precedes_promtool_and_output_writes(self):
        marker = self.output / "promtool-ran"
        stub = self.output / "unexpected-promtool"
        stub.write_text(f"#!/bin/sh\n: > {shlex.quote(str(marker))}\nexit 1\n", encoding="utf-8")
        stub.chmod(0o700)
        digest = self.expected["fast"]["fixture_inputs_sha256"]
        wrong = ("0" if digest[0] != "0" else "1") + digest[1:]
        for manifest in ([], ["--fixture-inputs-manifest", self.manifest]):
            with self.subTest(manifest=bool(manifest)):
                result = cli(self.checkout, *self.command, *manifest, f"--fixture-inputs-sha256={wrong}",
                             "--promtool", stub, status=2)
                self.assertIn(wrong, result.stderr)
                self.assertIn(digest, result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertFalse(marker.exists())
                self.assertFalse(self.report.exists())
                self.assertFalse(self.junit.exists())
                self.assertEqual(list(self.checkout.iterdir()), [])

    def test_rule_archive_and_fixture_archive_can_be_replayed_together(self):
        saved = self.output / "passing.zip"
        cli(self.checkout, *self.command, "--promtool", PROMTOOL, "--export-passing", saved, status=1)
        replay = self.output / "replayed.json"
        cli(self.checkout, "compare-candidates", *SHARED, "--from-passing", saved,
            "--fixture-inputs-archive", self.archive, "--fixture-inputs-manifest", self.manifest,
            "--json-report", replay, "--promtool", PROMTOOL)
        report = json.loads(replay.read_bytes())
        candidate, = report["candidates"]
        self.assertEqual(candidate["name"], "fast")
        self.assertEqual(candidate["comparison"], self.expected["fast"])
        self.assertEqual(report["fixture_inputs_sha256"], self.expected["fast"]["fixture_inputs_sha256"])
        self.assertEqual(list(self.checkout.iterdir()), [])
