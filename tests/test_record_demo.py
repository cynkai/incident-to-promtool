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


class RecordDemoTests(unittest.TestCase):
    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_recorded_fixture_and_reports_reproduce_after_relocation(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            tool = str(Path(PROMTOOL).resolve())
            env = dict(os.environ, PATH="", PROMTOOL=tool)

            def run(cwd, *args, status=0):
                result = subprocess.run([sys.executable, "-E", "-S", CLI, *args], cwd=cwd, env=env,
                                        capture_output=True, timeout=30)
                self.assertEqual(result.returncode, status, result.stderr)
                return result.stdout

            output = run(root, "demo", "--record", "--output-dir", "saved")
            saved = (root / "saved").rename(root / "relocated demo")
            self.assertEqual(output, (saved / "review.md").read_bytes())
            inputs = {"incident.matrix.json", "before.rules.yml", "after.rules.yml"}
            self.assertEqual({path.name for path in saved.iterdir()}, {
                *inputs, "record.json", "queue.test.yml", "capture.json", "review.md", "review.json", "review.xml",
            })
            for name in inputs:
                self.assertEqual((saved / name).read_bytes(), (SAMPLE / name).read_bytes())
            for name in ("queue.test.yml", "before.rules.yml"):
                self.assertEqual((saved / name).read_bytes(), (ROOT / "demo/record" / name).read_bytes())
            config = json.loads((saved / "record.json").read_bytes())
            self.assertNotIn("expectations", config)
            self.assertEqual(config["rule_files"], ["before.rules.yml"])

            # The generated test works with promtool alone, including its relative rule path.
            fixture = saved / "queue.test.yml"
            native = subprocess.run([tool, "test", "rules", fixture], cwd=root, capture_output=True, timeout=15)
            self.assertEqual(native.returncode, 0, native.stderr + native.stdout)
            checks = json.loads(fixture.read_bytes())["tests"][0]["alert_rule_test"]
            self.assertEqual([row["eval_time"] for row in checks], ["0s", "60s", "120s", "180s", "240s", "300s"])
            firing = [{"exp_labels": {"pod": "worker-1", "service": "checkout"}, "exp_annotations": {}}]
            self.assertEqual([row["exp_alerts"] for row in checks], [[], firing, firing, firing, firing, []])
            rebuilt = run(saved, "record", "record.json", "--matrix", "incident.matrix.json",
                          "--alertname", "QueueBacklog", "--output", "rebuilt.test.yml",
                          "--summary-format", "json", "--promtool", tool)
            self.assertEqual((saved / "rebuilt.test.yml").read_bytes(), fixture.read_bytes())
            capture = json.loads((saved / "capture.json").read_bytes())
            self.assertEqual(json.loads(rebuilt)["fixture_sha256"], capture["fixture_sha256"])

            compare = ["compare", "queue.test.yml", "--capture-summary", "capture.json", "--promtool", tool]
            replay = run(saved, *compare, "--before", "before.rules.yml", "--after", "after.rules.yml",
                         "--json-report", "again.json", "--junit-report", "again.xml", status=1)
            self.assertEqual(replay, output)
            for suffix in ("json", "xml"):
                self.assertEqual((saved / f"review.{suffix}").read_bytes(), (saved / f"again.{suffix}").read_bytes())
            report = json.loads((saved / "review.json").read_bytes())
            self.assertEqual(report["summary"]["before"], {"matched": 6, "total": 6})
            self.assertEqual(report["summary"]["after"], {"matched": 4, "total": 6})
            self.assertEqual(report["summary"]["newly_failed"], 2)
            xml = ElementTree.parse(saved / "review.xml").getroot()
            self.assertEqual((xml.get("tests"), xml.get("failures")), ("6", "2"))
            second, third = xml.findall(".//failure")
            self.assertIn('pod="worker-2"', second.text)
            self.assertIn('pod="worker-3"', third.text)
            run(saved, *compare, "--before", "after.rules.yml", "--after", "before.rules.yml")

    def test_record_and_churn_are_separate_demo_modes(self):
        with TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, CLI, "demo", "--record", "--churn", "--output-dir", "saved"],
                                    cwd=directory, capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 2)
            self.assertIn(b"--record", result.stderr)
            self.assertEqual(list(Path(directory).iterdir()), [])
