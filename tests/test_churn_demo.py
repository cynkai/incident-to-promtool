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
SAMPLE = ROOT / "demo/churn"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))


class ChurnDemoTests(unittest.TestCase):
    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_chart_matches_native_alert_identities_at_every_minute(self):
        # Ask promtool to assert each label set directly, independent of the timeline parser.
        with TemporaryDirectory() as directory:
            path = Path(directory) / "every-minute.test.yml"
            subprocess.run([sys.executable, CLI, SAMPLE / "demo.json", "--matrix", SAMPLE / "incident.matrix.json",
                            "--output", path], capture_output=True, check=True, timeout=15)
            fixture = json.loads(path.read_bytes())
            for side, pods in (("before", (1, 1, 1, 1)), ("after", (1, 2, 3, 1))):
                fixture["rule_files"] = [str(SAMPLE / f"{side}.rules.yml")]
                fixture["tests"][0]["alert_rule_test"] = [
                    {"eval_time": f"{minute}m", "alertname": "QueueBacklog",
                     "exp_alerts": [] if pod is None else [
                         {"exp_labels": {"pod": f"worker-{pod}", "service": "checkout"}}]}
                    for minute, pod in enumerate((None, *pods, None))
                ]
                path.write_text(json.dumps(fixture), encoding="utf-8")
                result = subprocess.run([PROMTOOL, "test", "rules", path], capture_output=True, timeout=15)
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_churn_between_passing_checkpoints_replays_after_export(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            tool = str(Path(PROMTOOL).resolve())
            env = dict(os.environ, PATH="", PROMTOOL=tool)

            def run(cwd, *args, status=0):
                result = subprocess.run([sys.executable, "-E", "-S", CLI, *args], cwd=cwd, env=env,
                                        capture_output=True, timeout=30)
                self.assertEqual(result.returncode, status, result.stderr)
                return result.stdout

            output = run(root, "demo", "--churn", "--output-dir", "saved")
            saved = (root / "saved").rename(root / "relocated demo")
            self.assertEqual(output, (SAMPLE / "review.md").read_bytes())
            self.assertEqual(output, (saved / "review.md").read_bytes())
            self.assertEqual({path.name for path in saved.iterdir()}, {
                "demo.json", "incident.matrix.json", "before.rules.yml", "after.rules.yml",
                "queue.test.yml", "capture.json", "review.md", "review.json", "review.xml",
            })
            compare = ["compare", "queue.test.yml", "--promtool", tool, "--capture-summary", "capture.json",
                       "--timeline-alertname", "QueueBacklog", "--timeline-end", "5m", "--timeline-fire-by", "1m",
                       "--timeline-resolve-by", "5m", "--timeline-max-refires", "0", "--timeline-max-firing-instances", "1"]
            candidate = ["--before", "before.rules.yml", "--after", "after.rules.yml"]
            limit = ["--timeline-max-distinct-instances", "1"]
            run(saved, *compare, *candidate)
            replay = run(saved, *compare, *candidate, *limit, "--json-report", "again.json",
                         "--junit-report", "again.xml", status=1)
            self.assertEqual(replay, output)
            for suffix in ("json", "xml"):
                self.assertEqual((saved / f"review.{suffix}").read_bytes(), (saved / f"again.{suffix}").read_bytes())

            report = json.loads((saved / "review.json").read_bytes())
            self.assertTrue(report["gate"]["passed"])
            for side in ("before", "after"):
                self.assertEqual(report["summary"][side], {"matched": 4, "total": 4})
            timeline = report["timeline"]
            for key in ("deadline_gate", "resolution_gate", "refire_gate", "instance_gate"):
                self.assertTrue(timeline[key]["passed"])
            self.assertFalse(timeline["passed"])
            gate = timeline["distinct_instance_gate"]
            self.assertFalse(gate["passed"])
            self.assertEqual(gate["max_distinct_instances"], 1)
            self.assertEqual(gate["groups"], [{
                "group": 1, "status": "too_many_distinct_instances", "before_distinct": 1, "after_distinct": 3,
                "before_varying_labels": [], "after_varying_labels": ["pod"],
                "first_excess_offset_ms": 120_000, "first_excess_count": 2,
            }])
            xml = ElementTree.parse(saved / "review.xml").getroot()
            self.assertEqual((xml.get("tests"), xml.get("failures")), ("5", "1"))
            failure, = xml.findall(".//failure")
            self.assertEqual(json.loads(failure.text)["distinct_instance_gate"], gate)

            run(saved, *compare, "--before", "after.rules.yml", "--after", "before.rules.yml",
                *limit, "--json-report", "restored.json")
            restored = json.loads((saved / "restored.json").read_bytes())["timeline"]
            self.assertTrue(restored["passed"])
            group, = restored["distinct_instance_gate"]["groups"]
            self.assertEqual((group["before_distinct"], group["after_distinct"]), (3, 1))
            self.assertEqual(group["after_varying_labels"], [])

    def test_churn_and_fanout_are_separate_demo_modes(self):
        with TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, CLI, "demo", "--churn", "--fanout", "--output-dir", "saved"],
                                    cwd=directory, capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 2)
            self.assertIn(b"--churn", result.stderr)
            self.assertEqual(list(Path(directory).iterdir()), [])
