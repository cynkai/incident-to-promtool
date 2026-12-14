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


class FanoutDemoTests(unittest.TestCase):
    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_chart_matches_native_alerts_at_every_minute(self):
        # Check the illustrated pod counts independently of the timeline parser.
        sample = ROOT / "demo/fanout"
        with TemporaryDirectory() as directory:
            path = Path(directory) / "every-minute.test.yml"
            subprocess.run([sys.executable, CLI, sample / "demo.json", "--matrix", sample / "incident.matrix.json",
                            "--output", path], capture_output=True, check=True, timeout=15)
            fixture = json.loads(path.read_bytes())
            for side, counts in (("before", [0, 1, 1, 1, 1, 0]), ("after", [0, 1, 2, 3, 1, 0])):
                fixture["rule_files"] = [str(sample / f"{side}.rules.yml")]
                fixture["tests"][0]["alert_rule_test"] = [
                    {"eval_time": f"{minute}m", "alertname": "QueueBacklog",
                     "exp_alerts": [{"exp_labels": {"pod": f"worker-{index}", "service": "checkout"}}
                                    for index in range(1, count + 1)]}
                    for minute, count in enumerate(counts)
                ]
                path.write_text(json.dumps(fixture), encoding="utf-8")
                result = subprocess.run([PROMTOOL, "test", "rules", path], capture_output=True, timeout=15)
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_fanout_between_passing_checkpoints_replays_after_export(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            tool = str(Path(PROMTOOL).resolve())
            env = dict(os.environ, PATH="", PROMTOOL=tool)

            def run(cwd, *args, status=0):
                result = subprocess.run([sys.executable, "-E", "-S", CLI, *args], cwd=cwd, env=env,
                                        capture_output=True, timeout=30)
                self.assertEqual(result.returncode, status, result.stderr)
                return result.stdout

            output = run(root, "demo", "--fanout", "--output-dir", "saved")
            saved = (root / "saved").rename(root / "relocated demo")
            self.assertEqual(output, (ROOT / "demo/fanout/review.md").read_bytes())
            self.assertEqual(output, (saved / "review.md").read_bytes())
            self.assertEqual({path.name for path in saved.iterdir()}, {
                "demo.json", "incident.matrix.json", "before.rules.yml", "after.rules.yml",
                "queue.test.yml", "capture.json", "review.md", "review.json", "review.xml",
            })
            compare = ["compare", "queue.test.yml", "--before", "before.rules.yml", "--promtool", tool,
                       "--capture-summary", "capture.json", "--timeline-alertname", "QueueBacklog",
                       "--timeline-end", "5m", "--timeline-fire-by", "1m", "--timeline-resolve-by", "5m",
                       "--timeline-max-refires", "0"]
            limit = ["--timeline-max-firing-instances", "1"]
            run(saved, *compare, "--after", "after.rules.yml")
            replay = run(saved, *compare, "--after", "after.rules.yml", *limit, "--json-report", "again.json",
                         "--junit-report", "again.xml", status=1)
            self.assertEqual(replay, output)
            for suffix in ("json", "xml"):
                self.assertEqual((saved / f"review.{suffix}").read_bytes(), (saved / f"again.{suffix}").read_bytes())

            report = json.loads((saved / "review.json").read_bytes())
            for side in ("before", "after"):
                self.assertEqual(report["summary"][side], {"matched": 4, "total": 4})
            timeline = report["timeline"]
            self.assertTrue(report["gate"]["passed"])
            for key in ("deadline_gate", "resolution_gate", "refire_gate"):
                self.assertTrue(timeline[key]["passed"])
            self.assertFalse(timeline["passed"])
            gate = timeline["instance_gate"]
            self.assertFalse(gate["passed"])
            self.assertEqual(gate["max_firing_instances"], 1)
            self.assertEqual(gate["groups"], [{
                "group": 1, "status": "too_many_instances", "before_peak": 1, "after_peak": 3,
                "before_peak_offset_ms": 60_000, "after_peak_offset_ms": 180_000,
                "first_excess_offset_ms": 120_000, "first_excess_count": 2, "excess_ticks": 2,
            }])
            xml = ElementTree.parse(saved / "review.xml").getroot()
            self.assertEqual((xml.get("tests"), xml.get("failures")), ("5", "1"))
            failure, = xml.findall(".//failure")
            self.assertEqual(json.loads(failure.text)["instance_gate"], gate)

            run(saved, *compare, "--after", "after.rules.yml", *limit, "--timeline-match-label", "pod=worker-1")
            # A threshold of 50 keeps the original worker firing without alerting on the other pods.
            candidate = (saved / "after.rules.yml").read_bytes()
            (saved / "tuned.rules.yml").write_bytes(candidate.replace(b"queue > 10", b"queue > 50"))
            run(saved, *compare, "--after", "tuned.rules.yml", *limit)

    def test_fanout_cannot_be_combined_with_a_second_demo(self):
        with TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, CLI, "demo", "--fanout", "--quiet", "--output-dir", "saved"],
                                    cwd=directory, capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 2)
            self.assertIn(b"--fanout", result.stderr)
            self.assertEqual(list(Path(directory).iterdir()), [])
