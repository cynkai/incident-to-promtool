import importlib.util
from html import unescape
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from xml.etree import ElementTree
from zipfile import ZipFile


CLI = Path(__file__).resolve().parents[1] / "incident_to_promtool.py"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))
HAS_SWEEP = bool(PROMTOOL and importlib.util.find_spec("yaml"))


class SweepDemoTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        self.caller = self.work / "outside checkout"
        self.caller.mkdir()
        self.scratch = self.work / "temp files"
        self.scratch.mkdir()

    def cli(self, *args, cwd=None, promtool=None):
        cwd = cwd or self.caller
        env = dict(os.environ, PATH="", TMPDIR=os.path.relpath(self.scratch, cwd),
                   PROMTOOL=os.path.abspath(promtool or PROMTOOL or sys.executable))
        return subprocess.run([sys.executable, CLI, *args], cwd=cwd, env=env, capture_output=True, timeout=30)

    @unittest.skipUnless(HAS_SWEEP, "promtool and PyYAML are required for the retention demo")
    def test_default_exploration_exports_both_incidents_for_an_identical_replay(self):
        demo = self.cli("demo", "--sweep", "--output-dir", "queue review")
        self.assertEqual(demo.returncode, 0, demo.stderr)
        moved = self.work / "moved review"
        (self.caller / "queue review").rename(moved)
        self.assertEqual({path.name for path in moved.iterdir()}, {
            "flapping.incident.json", "flapping.matrix.json", "incident.json", "incident.matrix.json",
            "baseline.rules.yml", "sweep.policy.json", "queue.test.yml", "capture.json", "recovery.test.yml",
            "recovery.capture.json", "review.md", "review.json", "review.xml",
        })
        markdown = (moved / "review.md").read_bytes()
        self.assertTrue(demo.stdout.endswith(markdown))
        report = json.loads((moved / "review.json").read_bytes())
        self.assertFalse(report["passed"])
        self.assertEqual(report["sweep"]["passing_values"], ["1m"])
        self.assertEqual([row["name"] for row in report["candidates"]], ["0s", "1m", "2m", "4m"])
        checks = report["candidates"][2]["comparison"]["timeline_policy"]["checks"]
        self.assertEqual([(check["fixture_path"], check["passed"]) for check in checks],
                         [("queue.test.yml", True), ("recovery.test.yml", False)])
        replay = self.cli(
            "compare-candidates", "queue.test.yml", "recovery.test.yml", "--before", "baseline.rules.yml",
            "--capture-summary", "capture.json", "--capture-summary", "recovery.capture.json",
            "--timeline-policy", "sweep.policy.json", "--vary-alert", "PaymentQueueBacklog",
            "--keep-firing-for", "0s", "--keep-firing-for", "1m", "--keep-firing-for", "2m", "--keep-firing-for", "4m",
            "--promtool", os.path.abspath(PROMTOOL), "--json-report", "replayed.json", "--junit-report", "replayed.xml",
            cwd=moved,
        )
        self.assertEqual(replay.returncode, 1, replay.stderr)
        self.assertEqual(replay.stdout, markdown)
        for extension in ("json", "xml"):
            self.assertEqual((moved / f"replayed.{extension}").read_bytes(), (moved / f"review.{extension}").read_bytes())

    @unittest.skipUnless(HAS_SWEEP, "promtool and PyYAML are required for the retention demo")
    def test_custom_all_pass_and_all_fail_are_both_completed_explorations(self):
        for values, passed in ((["60s"], True), (["4m", "0s"], False)):
            with self.subTest(values=values):
                options = [f"--keep-firing-for={value}" for value in values]
                demo = self.cli("demo", "--sweep", *options)
                self.assertEqual(demo.returncode, 0, demo.stderr)
                verdict = b"Passed" if passed else b"Failed"
                self.assertIn(b"Overall result for all tested values **" + verdict + b"**", demo.stdout)
                for value in values:
                    self.assertIn(b"<code>" + value.encode() + b"</code>", demo.stdout)
                self.assertEqual(list(self.caller.iterdir()), [])
                self.assertEqual(list(self.scratch.iterdir()), [])

    @unittest.skipUnless(HAS_SWEEP, "promtool and PyYAML are required for the firing and retention demo")
    def test_joint_sweep_identifies_the_false_page_and_replays_after_relocation(self):
        durations = ("0s", "1m", "2m")
        options = [f"--{field}={value}" for field in ("for", "keep-firing-for") for value in durations]
        demo = self.cli("demo", "--sweep", *options, "--output-dir", "exploration")
        self.assertEqual(demo.returncode, 0, demo.stderr)
        moved = self.work / "grid after relocation"
        (self.caller / "exploration").rename(moved)
        self.assertEqual(len(list(moved.iterdir())), 17)
        for name in ("spike.incident.json", "spike.matrix.json", "spike.test.yml", "spike.capture.json"):
            self.assertTrue((moved / name).is_file(), name)
        self.assertIn(b"stay quiet at 1m, 2m and 3m", demo.stdout)
        markdown = unescape((moved / "review.md").read_text(encoding="utf-8"))
        blockers = markdown.partition("### First blocking timing check per candidate")[2].partition("\n### ")[0]
        self.assertIn(
            "for=1m, keep_firing_for=0s</code> | <code>queue.test.yml</code> | "
            "<code>PaymentQueueBacklog</code> | 1 | Max refires 0 | "
            "1 observed. Too many refires (first excess refire at 300s) |", blockers,
        )
        self.assertIn(
            "for=1m, keep_firing_for=2m</code> | <code>recovery.test.yml</code> | "
            "<code>PaymentQueueBacklog</code> | 1 | Resolve by 240s | Resolved at 300s (Late) |", blockers,
        )
        self.assertNotIn("for=1m, keep_firing_for=1m", blockers)
        review = json.loads((moved / "review.json").read_bytes())
        self.assertEqual(review["sweep"]["passing_combinations"], [{"for": "1m", "keep_firing_for": "1m"}])
        immediate_failures = {"0s": [60_000], "1m": [60_000, 120_000], "2m": [60_000, 120_000, 180_000]}
        observed = []
        for row in review["candidates"]:
            delay, hold = (row["parameter_values"][field] for field in ("for", "keep_firing_for"))
            observed.append((delay, hold))
            spike = next(fixture for fixture in row["comparison"]["fixtures"] if fixture["path"] == "spike.test.yml")
            offsets = [change["offset_ms"] for change in spike["changes"]]
            self.assertEqual(offsets, immediate_failures[hold] if delay == "0s" else [])
        self.assertEqual(observed, [(delay, hold) for delay in durations for hold in durations])

        replay = self.cli(
            "compare-candidates", "queue.test.yml", "recovery.test.yml", "spike.test.yml", "--before", "baseline.rules.yml",
            "--capture-summary", "capture.json", "--capture-summary", "recovery.capture.json",
            "--capture-summary", "spike.capture.json", "--timeline-policy", "sweep.policy.json",
            "--vary-alert", "PaymentQueueBacklog", *options, "--promtool", os.path.abspath(PROMTOOL),
            "--json-report", "relocated.json", "--junit-report", "relocated.xml", cwd=moved,
        )
        self.assertEqual(replay.returncode, 1, replay.stderr)
        self.assertEqual(replay.stdout, (moved / "review.md").read_bytes())
        for extension in ("json", "xml"):
            self.assertEqual((moved / f"review.{extension}").read_bytes(), (moved / f"relocated.{extension}").read_bytes())
        cases = ElementTree.parse(moved / "review.xml").findall(".//testcase")
        self.assertEqual((len(cases), sum(c.find("failure") is not None for c in cases)), (99, 22))

    @unittest.skipUnless(HAS_SWEEP, "promtool and PyYAML are required for the firing delay demo")
    def test_only_firing_delay_keeps_original_retention_and_reports_all_failed_as_explored(self):
        demo = self.cli("demo", "--sweep", "--for=0s", "--for=1m", "--output-dir", "delays")
        self.assertEqual(demo.returncode, 0, demo.stderr)
        report = json.loads((self.caller / "delays" / "review.json").read_bytes())
        self.assertEqual(report["sweep"]["field"], "for")
        self.assertEqual(report["sweep"]["passing_values"], [])
        self.assertEqual([row["name"] for row in report["candidates"]], ["0s", "1m"])
        for row in report["candidates"]:
            flapping = row["comparison"]["timeline_policy"]["checks"][0]
            self.assertEqual(flapping["refire_gate"]["groups"][0]["after_refires"], 1)

    @unittest.skipUnless(HAS_SWEEP, "promtool and PyYAML are required to replay a saved rule set")
    def test_saved_grid_winner_replays_all_three_incidents_after_relocation(self):
        options = [f"--{field}={value}" for field in ("for", "keep-firing-for") for value in ("0s", "1m", "2m")]
        demo = self.cli("demo", "--sweep", *options, "--save-passing", "--output-dir", "grid")
        self.assertEqual(demo.returncode, 0, demo.stderr)
        self.assertIn(b"export-candidate passing-rules.zip --list", demo.stderr)
        moved = self.work / "moved grid"
        (self.caller / "grid").rename(moved)
        self.assertEqual(len(list(moved.iterdir())), 18)
        with ZipFile(moved / "passing-rules.zip") as archive:
            self.assertEqual(json.loads(archive.read("manifest.json"))["schema_version"], 1)
        self.assertNotIn(b"--explain", demo.stderr)
        report = json.loads((moved / "review.json").read_bytes())
        winner, = [row for row in report["candidates"] if row["passed"]]
        self.assertEqual(winner["parameter_values"], {"for": "1m", "keep_firing_for": "1m"})
        listed = self.cli("export-candidate", "passing-rules.zip", "--list", cwd=moved)
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertIn(winner["name"].encode(), listed.stdout)
        selected = self.cli("export-candidate", "passing-rules.zip", "--output-dir", "selected rules", cwd=moved)
        self.assertEqual(selected.returncode, 0, selected.stderr)
        replay = self.cli(
            "compare", "queue.test.yml", "recovery.test.yml", "spike.test.yml", "--before", "baseline.rules.yml",
            "--after", "selected rules/rules-1.yml", "--capture-summary", "capture.json",
            "--capture-summary", "recovery.capture.json", "--capture-summary", "spike.capture.json",
            "--timeline-policy", "sweep.policy.json", "--promtool", os.path.abspath(PROMTOOL),
            "--json-report", "winner.json", cwd=moved,
        )
        self.assertEqual(replay.returncode, 0, replay.stderr)
        self.assertEqual(json.loads((moved / "winner.json").read_bytes()), winner["comparison"])

    @unittest.skipUnless(HAS_SWEEP, "promtool and PyYAML are required to produce evidence for the sweep")
    def test_saved_grid_evidence_explains_the_winner_from_the_archive_alone(self):
        options = [f"--{field}={value}" for field in ("for", "keep-firing-for") for value in ("0s", "1m", "2m")]
        demo = self.cli("demo", "--sweep", *options, "--save-passing", "--include-evidence", "--output-dir", "grid")
        self.assertEqual(demo.returncode, 0, demo.stderr)
        self.assertIn(b"export-candidate passing-rules.zip --explain", demo.stderr)
        saved = self.caller / "grid"
        self.assertEqual(len(list(saved.iterdir())), 18)
        winner, = [row for row in json.loads((saved / "review.json").read_bytes())["candidates"] if row["passed"]]
        self.assertEqual(winner["parameter_values"], {"for": "1m", "keep_firing_for": "1m"})
        archive = self.caller / "passing-rules.zip"
        (saved / archive.name).rename(archive)
        shutil.rmtree(saved)
        with ZipFile(archive) as evidence:
            self.assertEqual(json.loads(evidence.read("manifest.json"))["schema_version"], 2)

        explain = ["export-candidate", archive.name, "--explain"]
        result = self.cli(*explain, "--format", "json", promtool=self.work / "absent-promtool")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report, winner["comparison"])
        self.assertEqual(report["summary"]["after"], {"matched": 9, "total": 9})
        fixtures = {row["path"]: row["after"]["matched"] for row in report["fixtures"]}
        self.assertEqual(fixtures, {"queue.test.yml": 3, "recovery.test.yml": 3, "spike.test.yml": 3})
        for check, resolution in zip(report["timeline_policy"]["checks"], (480_000, 240_000), strict=True):
            self.assertTrue(check["passed"])
            self.assertEqual(check["deadline_gate"]["groups"][0]["after_first_firing_offset_ms"], 120_000)
            self.assertEqual(check["resolution_gate"]["groups"][0]["after_resolved_offset_ms"], resolution)
            self.assertEqual(check["refire_gate"]["groups"][0]["after_refires"], 0)
        markdown = self.cli(*explain, promtool=self.work / "absent-promtool")
        self.assertEqual(markdown.returncode, 0, markdown.stderr)
        for name in fixtures:
            self.assertIn(name.encode(), markdown.stdout)
        self.assertEqual(list(self.caller.iterdir()), [archive])

    @unittest.skipUnless(HAS_SWEEP, "promtool and PyYAML are required to save passing rule sets")
    def test_saved_sweeps_with_multiple_or_zero_passing_candidates(self):
        import yaml

        for folder, durations, winners in (("multiple", ["20s", "10s"], ["20s", "10s"]), ("none", ["4m"], [])):
            with self.subTest(folder=folder):
                options = [f"--keep-firing-for={value}" for value in durations]
                demo = self.cli("demo", "--sweep", *options, "--output-dir", folder, "--save-passing")
                self.assertEqual(demo.returncode, 0, demo.stderr)
                saved = self.caller / folder
                self.assertEqual(len(list(saved.iterdir())), 14)
                report = json.loads((saved / "review.json").read_bytes())
                self.assertEqual(report["sweep"]["passing_values"], winners)
                listed = self.cli("export-candidate", "passing-rules.zip", "--list", cwd=saved)
                self.assertEqual(listed.returncode, 0, listed.stderr)
                select = ["export-candidate", "passing-rules.zip", "--output-dir", "selected"]
                self.assertEqual(self.cli(*select, cwd=saved).returncode, 2)
                self.assertFalse((saved / "selected").exists())
                if winners:
                    self.assertLess(listed.stdout.index(b"20s"), listed.stdout.index(b"10s"))
                    result = self.cli(*select, "--candidate", "10s", cwd=saved)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    rules = yaml.safe_load((saved / "selected" / "rules-1.yml").read_bytes())
                    self.assertEqual(rules["groups"][0]["rules"][0]["keep_firing_for"], "10s")
                else:
                    self.assertNotIn(b"4m", listed.stdout)

    def test_save_passing_requires_a_sweep_and_a_destination(self):
        for options in (["--save-passing", "--output-dir", "unpublished"], ["--sweep", "--save-passing"]):
            with self.subTest(options=options):
                result = self.cli("demo", *options, "--promtool", "absent-engine")
                self.assertEqual(result.returncode, 2)
                self.assertIn(b"--save-passing requires --sweep and --output-dir", result.stderr)
                self.assertFalse(result.stdout)
                self.assertEqual(list(self.caller.iterdir()), [])

    def test_include_evidence_requires_save_passing_before_engine_lookup(self):
        for options in ([], ["--sweep"], ["--recovery"]):
            with self.subTest(options=options):
                result = self.cli("demo", *options, "--include-evidence", "--output-dir", "unpublished",
                                  "--promtool", "absent-engine")
                self.assertEqual(result.returncode, 2)
                self.assertIn(b"--include-evidence requires --save-passing", result.stderr)
                self.assertFalse(result.stdout)
                self.assertEqual(list(self.caller.iterdir()), [])

    def test_sweep_options_are_exclusive_and_fail_without_exporting(self):
        for arguments in (["--for", "1m"], ["--keep-firing-for", "1m"], ["--sweep", "--candidate-for", "2m"],
                          ["--sweep", "--flapping"], ["--sweep", "--recovery"]):
            with self.subTest(arguments=arguments):
                result = self.cli("demo", *arguments, "--output-dir", "unpublished")
                self.assertEqual(result.returncode, 2)
                self.assertIn(b"--sweep", result.stderr.strip().splitlines()[-1])
                self.assertFalse(result.stdout)
                self.assertEqual(list(self.caller.iterdir()), [])

    @unittest.skipUnless(importlib.util.find_spec("yaml"), "PyYAML is required to exercise the replay engine")
    def test_duplicate_values_and_native_errors_leave_no_partial_case(self):
        for values in (["1m", "60s"], ["1m"]):
            with self.subTest(values=values):
                result = self.cli("demo", "--sweep", *(f"--keep-firing-for={value}" for value in values),
                                  "--promtool", sys.executable, "--output-dir", "unpublished")
                self.assertEqual(result.returncode, 2)
                self.assertFalse(result.stdout)
                self.assertTrue(result.stderr.strip())
                self.assertEqual(list(self.caller.iterdir()), [])
                self.assertEqual(list(self.scratch.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
