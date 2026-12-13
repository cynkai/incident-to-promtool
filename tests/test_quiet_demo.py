import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "incident_to_promtool.py"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))


class QuietDemoTests(unittest.TestCase):
    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_exported_demo_finds_a_false_alarm_between_passing_checkpoints(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            tool = str(Path(PROMTOOL).resolve())
            env = dict(os.environ, PATH="", PROMTOOL=tool)

            def run(cwd, *args, status=0):
                result = subprocess.run([sys.executable, "-E", "-S", CLI, *args], cwd=cwd, env=env,
                                        capture_output=True, timeout=30)
                self.assertEqual(result.returncode, status, result.stderr)
                return result.stdout

            output = run(root, "demo", "--quiet", "--output-dir", "saved")
            self.assertIn("**Overall result — Failed** (alert timing)", output.decode().splitlines()[2])
            saved = (root / "saved").rename(root / "relocated quiet demo")
            self.assertEqual(output, (ROOT / "demo/quiet/review.md").read_bytes())
            self.assertEqual(output, (saved / "review.md").read_bytes())
            self.assertEqual({path.name for path in saved.iterdir()}, {
                "demo.json", "incident.matrix.json", "before.rules.yml", "after.rules.yml",
                "queue.test.yml", "capture.json", "review.md", "review.json", "review.xml",
            })

            compare = ["compare", "queue.test.yml", "--before", "before.rules.yml", "--promtool", tool,
                       "--capture-summary", "capture.json", "--timeline-alertname", "QueueBacklog",
                       "--timeline-end", "8m", "--timeline-fire-by", "7m"]
            candidate = ["--after", "after.rules.yml"]
            quiet = ["--timeline-quiet-through", "4m"]
            run(saved, *compare, *candidate)
            replayed = run(saved, *compare, *candidate, *quiet, "--json-report", "again.json",
                           "--junit-report", "again.xml", status=1)
            self.assertEqual(replayed, output)
            for suffix in ("json", "xml"):
                self.assertEqual((saved / f"review.{suffix}").read_bytes(), (saved / f"again.{suffix}").read_bytes())

            report = json.loads((saved / "review.json").read_bytes())
            for side in ("before", "after"):
                self.assertEqual(report["summary"][side], {"matched": 3, "total": 3})
            timeline = report["timeline"]
            self.assertTrue(timeline["deadline_gate"]["passed"])
            self.assertFalse(timeline["quiet_gate"]["passed"])
            self.assertEqual(timeline["quiet_gate"]["quiet_through_ms"], 240_000)
            group, = timeline["groups"]
            self.assertEqual(group["before"]["first_firing_offset_ms"], 420_000)
            self.assertEqual(group["after"]["firing_intervals"], [
                {"start_offset_ms": 120_000, "end_offset_ms": 120_000},
                {"start_offset_ms": 300_000, "end_offset_ms": 480_000},
            ])
            xml = ElementTree.parse(saved / "review.xml").getroot()
            self.assertEqual((xml.get("tests"), xml.get("failures")), ("4", "1"))
            failure, = xml.findall(".//failure")
            self.assertEqual(json.loads(failure.text)["quiet_gate"], timeline["quiet_gate"])

            # Restoring the hold suppresses the spike and still meets the 7m deadline.
            run(saved, *compare, "--after", "before.rules.yml", *quiet)

    @unittest.skipUnless(PROMTOOL and importlib.util.find_spec("yaml"), "needs promtool and PyYAML")
    def test_sweep_separates_false_alarm_and_late_firing(self):
        with TemporaryDirectory() as directory:
            saved = Path(directory) / "holds"
            cli = [sys.executable, CLI]
            subprocess.run([*cli, "demo", "--quiet", "--promtool", PROMTOOL, "--output-dir", saved],
                           check=True, capture_output=True, timeout=30)
            sweep = subprocess.run([
                *cli, "compare-candidates", "queue.test.yml", "--before", "before.rules.yml",
                "--capture-summary", "capture.json", "--vary-alert", "QueueBacklog",
                "--for", "0s", "--for", "1m", "--for", "2m", "--for", "3m",
                "--timeline-end", "8m", "--timeline-quiet-through", "4m", "--timeline-fire-by", "7m",
                "--promtool", PROMTOOL, "--json-report", "holds.json", "--export-passing", "passing-rules.zip",
                "--include-evidence", "--include-baseline",
            ], cwd=saved, capture_output=True, timeout=30)
            self.assertEqual(sweep.returncode, 1, sweep.stderr)
            self.assertEqual(sweep.stdout, (ROOT / "demo/quiet/holds.md").read_bytes())
            result = json.loads((saved / "holds.json").read_bytes())
            self.assertEqual(result["sweep"]["passing_values"], ["1m", "2m"])
            timings = [row["comparison"]["timeline"] for row in result["candidates"]]
            self.assertEqual([row["quiet_gate"]["passed"] for row in timings], [False, True, True, True])
            self.assertEqual([row["deadline_gate"]["passed"] for row in timings], [True, True, True, False])
            for hold in ("1m", "2m"):
                export = [*cli, "export-candidate", "passing-rules.zip", "--candidate", hold]
                evidence = subprocess.run([*export, "--explain", "--format", "json"], cwd=saved,
                                          check=True, capture_output=True, timeout=15)
                self.assertTrue(json.loads(evidence.stdout)["timeline"]["quiet_gate"]["passed"])
                patch = subprocess.run([*export, "--diff"], cwd=saved, check=True, capture_output=True, timeout=15)
                if hold == "1m":
                    lines = [line for line in patch.stdout.splitlines() if line.startswith((b"- ", b"+ "))]
                    self.assertEqual(lines, [b"-    for: 2m", b"+    for: 1m"])
                else:
                    self.assertEqual(patch.stdout, b"")

    def test_quiet_conflicts_with_other_demo_modes_before_export(self):
        with TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, CLI, "demo", "--quiet", "--region", "--output-dir", "saved"],
                                    cwd=directory, capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 2)
            self.assertIn(b"--quiet", result.stderr)
            self.assertEqual(list(Path(directory).iterdir()), [])
