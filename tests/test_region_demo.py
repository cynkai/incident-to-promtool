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


class RegionDemoTests(unittest.TestCase):
    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_exported_policy_detects_the_delay_hidden_by_the_other_region(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            tool = str(Path(PROMTOOL).resolve())
            env = dict(os.environ, PATH="", PROMTOOL=tool)

            def run(cwd, *args, status=0):
                result = subprocess.run([sys.executable, "-E", "-S", CLI, *args], cwd=cwd, env=env,
                                        capture_output=True, timeout=30)
                self.assertEqual(result.returncode, status, result.stderr)
                return result.stdout

            output = run(root, "demo", "--region", "--output-dir", "exported")
            saved = (root / "exported").rename(root / "regional replay")
            self.assertEqual(output, (ROOT / "demo/region/review.md").read_bytes())
            self.assertEqual(output, (saved / "review.md").read_bytes())
            self.assertEqual({path.name for path in saved.iterdir()}, {
                "demo.json", "incident.matrix.json", "before.rules.yml", "after.rules.yml", "timing.policy.json",
                "queue.test.yml", "capture.json", "review.md", "review.json", "review.xml",
            })
            compare = ["compare", "queue.test.yml", "--before", "before.rules.yml", "--after", "after.rules.yml",
                       "--capture-summary", "capture.json", "--promtool", tool]
            run(saved, *compare, "--timeline-alertname", "QueueBacklog", "--timeline-end", "5m",
                "--timeline-fire-by", "1m", "--json-report", "overall.json")
            overall = json.loads((saved / "overall.json").read_bytes())
            self.assertTrue(overall["timeline"]["deadline_gate"]["passed"])
            self.assertEqual(overall["timeline"]["groups"][0]["after"]["first_firing_offset_ms"], 60_000)

            reproduced = run(saved, *compare, "--timeline-policy", "timing.policy.json",
                             "--json-report", "again.json", "--junit-report", "again.xml", status=1)
            self.assertEqual(reproduced, output)
            for extension in ("json", "xml"):
                self.assertEqual((saved / f"review.{extension}").read_bytes(), (saved / f"again.{extension}").read_bytes())
            report = json.loads((saved / "review.json").read_bytes())
            for side in ("before", "after"):
                self.assertEqual(report["summary"][side], {"matched": 2, "total": 2})
            west, east = report["timeline_policy"]["checks"]
            self.assertEqual([check["match_labels"] for check in (west, east)], [{"region": "west"}, {"region": "east"}])
            self.assertTrue(west["deadline_gate"]["passed"])
            self.assertFalse(east["deadline_gate"]["passed"])
            self.assertEqual(east["groups"][0]["first_firing_delta_ms"], 120_000)
            xml = ElementTree.parse(saved / "review.xml").getroot()
            self.assertEqual((xml.get("tests"), xml.get("failures")), ("4", "1"))
            failed, = xml.findall(".//testcase[failure]")
            self.assertIn("east", failed.get("name"))

    def test_region_mode_conflicts_with_other_demos_before_export(self):
        with TemporaryDirectory() as directory:
            for extra in (["--group-order"], ["--candidate-for", "1m"]):
                result = subprocess.run([sys.executable, CLI, "demo", "--region", *extra, "--output-dir", "output"],
                                        cwd=directory, capture_output=True, timeout=10)
                self.assertEqual(result.returncode, 2)
                self.assertIn(b"--region", result.stderr)
                self.assertEqual(list(Path(directory).iterdir()), [])
