import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "incident_to_promtool.py"
DEMO = ROOT / "demo"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))
FIXTURE = "결제 incident.test.yml"
BASELINE = "before.rules.yml"
FAST = "after.rules.yml"
ALERT = "PaymentErrorsHigh"


@unittest.skipUnless(PROMTOOL, "promtool is required to produce comparison evidence")
class CandidateEvidenceReplayTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "original incident"
        self.source.mkdir()
        self.review = self.root / "offline review"
        self.review.mkdir()
        self.archive = self.review / "passing.zip"
        for name in (BASELINE, FAST):
            shutil.copyfile(DEMO / name, self.source / name)
        summary = self.run_cli(DEMO / "demo.json", "--matrix", DEMO / "incident.matrix.json",
                               "--output", FIXTURE, "--summary-format", "json")
        (self.source / "capture.json").write_bytes(summary.stdout)
        self.inputs = [FIXTURE, "--capture-summary", "capture.json", "--before", BASELINE]

    def run_cli(self, *args, offline=False, status=0):
        environment = os.environ.copy()
        command = [sys.executable]
        if offline:
            command.append("-S")
            environment.update(PATH="", PYTHONPATH="", PYTHONNOUSERSITE="1")
        result = subprocess.run(
            [*command, CLI, *args], cwd=self.review if offline else self.source,
            env=environment, capture_output=True, timeout=30,
        )
        self.assertEqual(result.returncode, status, result.stderr.decode(errors="replace"))
        return result

    def ordinary_review(self, after, *options):
        with tempfile.TemporaryDirectory(dir=self.root) as temp:
            path = Path(temp) / "comparison.json"
            result = self.run_cli("compare", *self.inputs, "--after", after, *options,
                                  "--promtool", PROMTOOL, "--json-report", path)
            return result.stdout, path.read_bytes()

    def assert_explanation(self, expected, *selection):
        for options, content in (([], expected[0]), (["--format", "json"], expected[1])):
            with self.subTest(selection=selection, format=options):
                shown = self.run_cli("export-candidate", self.archive, *selection, "--explain", *options, offline=True)
                self.assertEqual(shown.stdout, content)

    def test_policy_evidence_for_two_named_candidates_survives_removing_all_inputs(self):
        policy = "timing.policy.json"
        shutil.copyfile(DEMO / policy, self.source / policy)
        shared = ["--timeline-policy", policy, "--fixture-inputs-sha256=record"]
        medium = "medium.rules.yml"
        (self.source / medium).write_bytes((self.source / FAST).read_bytes().replace(b"for: 2m", b"for: 3m"))
        candidates = [("빠른 후보", FAST, 330_000), ("West / canary", medium, 390_000)]
        expected = {}
        for name, rules, first_fire in candidates:
            expected[name] = self.ordinary_review(rules, *shared)
            report = json.loads(expected[name][1])
            check, = report["timeline_policy"]["checks"]
            self.assertEqual(check["groups"][0]["after"]["first_firing_offset_ms"], first_fire)
            self.assertTrue(check["deadline_gate"]["passed"])
            self.assertTrue(report["fixture_inputs_sha256"])
        rules = (self.source / medium).read_bytes()
        calls = self.root / "native calls"
        proxy = self.root / "counting promtool"
        proxy.write_text(
            f'#!/bin/sh\nprintf "%s %s\\n" "$1" "$2" >> {shlex.quote(str(calls))}\n'
            f'exec {shlex.quote(PROMTOOL)} "$@"\n', encoding="utf-8",
        )
        proxy.chmod(0o755)
        named = [arg for name, path, _ in candidates for arg in ("--candidate", name, path)]
        self.run_cli("compare-candidates", *self.inputs, *named, "--candidate", "missed deadline", BASELINE,
                     *shared, "--promtool", proxy, "--export-passing", self.archive, "--include-evidence", status=1)
        self.assertEqual(calls.read_text().splitlines(), ["test rules"] * 4)
        shutil.rmtree(self.source)
        proxy.unlink()

        self.run_cli("export-candidate", self.archive, "--explain", offline=True, status=2)
        failed = self.run_cli("export-candidate", self.archive, "--explain", "--candidate", "missed deadline",
                              offline=True, status=2)
        self.assertEqual(failed.stdout, b"")
        for name in expected:
            self.assert_explanation(expected[name], "--candidate", name)
        self.assertEqual(list(self.review.iterdir()), [self.archive])
        destination = self.review / "export"
        selected = "West / canary"
        self.run_cli("export-candidate", self.archive, "--candidate", selected, "--output-dir", destination,
                     "--include-evidence", offline=True)
        self.assertEqual({p.name: p.read_bytes() for p in destination.iterdir()}, {
            "rules-1.yml": rules, "review.md": expected[selected][0], "review.json": expected[selected][1],
        })

    @unittest.skipUnless(importlib.util.find_spec("yaml"), "timing sweeps require PyYAML")
    def test_sweep_candidate_explains_its_inline_timing_result_offline(self):
        timing = ["--timeline-end=10m", "--timeline-fire-by=7m"]
        expected = self.ordinary_review(FAST, "--timeline-alertname", ALERT, *timing)
        timeline = json.loads(expected[1])["timeline"]
        self.assertEqual(timeline["groups"][0]["after"]["first_firing_offset_ms"], 330_000)
        self.run_cli("compare-candidates", *self.inputs, "--vary-alert", ALERT, "--for=6m", "--for=2m", *timing,
                     "--promtool", PROMTOOL, "--export-passing", self.archive, "--include-evidence", status=1)
        shutil.rmtree(self.source)
        self.assert_explanation(expected)
        self.assert_explanation(expected, "--candidate", "2m")

    def test_checkpoint_only_regressions_keep_existing_failure_and_rules_only_behavior(self):
        gate = "--gate=regressions"
        expected = self.ordinary_review(BASELINE, gate)
        report = json.loads(expected[1])
        self.assertEqual(report["gate"], {"mode": "regressions", "passed": True})
        self.assertEqual(report["summary"]["still_failing"], 1)
        self.assertNotIn("timeline", report)
        args = ["compare-candidates", *self.inputs, "--candidate", "existing rule", BASELINE,
                gate, "--promtool", PROMTOOL, "--export-passing"]
        legacy = self.review / "rules-only.zip"
        original = self.run_cli(*args, legacy)
        with_evidence = self.run_cli(*args, self.archive, "--include-evidence")
        self.assertEqual(original.stdout, with_evidence.stdout)
        with ZipFile(legacy) as archive:
            self.assertEqual(json.loads(archive.read("manifest.json"))["schema_version"], 1)
        shutil.rmtree(self.source)
        self.assert_explanation(expected)
        rejected = self.run_cli("export-candidate", legacy, "--explain", offline=True, status=2)
        self.assertEqual(rejected.stdout, b"")
        self.assertIn(b"--include-evidence", rejected.stderr)
        for index, archive in enumerate((legacy, self.archive)):
            destination = self.review / f"rules-only-{index}"
            self.run_cli("export-candidate", archive, "--output-dir", destination, offline=True)
            self.assertEqual({p.name: p.read_bytes() for p in destination.iterdir()},
                             {"rules-1.yml": (DEMO / BASELINE).read_bytes()})

    def test_missing_archive_option_or_late_native_error_publishes_nothing(self):
        args = ["compare-candidates", *self.inputs, "--candidate", "passes", FAST, "--promtool", PROMTOOL,
                "--json-report", self.review / "summary.json", "--junit-report", self.review / "summary.xml",
                "--include-evidence"]
        invalid = self.run_cli(*args, status=2)
        self.assertIn(b"--export-passing", invalid.stderr)
        self.assertEqual(list(self.review.iterdir()), [])
        (self.source / "invalid.yml").write_bytes(b"groups: [\n")
        failed = self.run_cli(*args, "--export-passing", self.archive, "--candidate", "broken", "invalid.yml", status=2)
        self.assertIn(b"broken", failed.stderr)
        self.assertEqual(failed.stdout, b"")
        self.assertEqual(list(self.review.iterdir()), [])
