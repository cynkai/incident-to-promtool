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


class MissingRuleDemoTests(unittest.TestCase):
    @unittest.skipUnless(PROMTOOL and importlib.util.find_spec("yaml"), "needs promtool and PyYAML")
    def test_rename_leaves_quiet_checks_green_until_coverage_is_required(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            tool = str(Path(PROMTOOL).resolve())
            env = dict(os.environ, PATH="", PROMTOOL=tool)

            def run(cwd, *args, status=0):
                result = subprocess.run([sys.executable, CLI, *args], cwd=cwd, env=env,
                                        capture_output=True, timeout=30)
                self.assertEqual(result.returncode, status, result.stderr)
                return result.stdout

            output = run(root, "demo", "--missing-rule", "--output-dir", "saved")
            saved = (root / "saved").rename(root / "relocated demo")
            self.assertEqual(output, (ROOT / "demo/missing_rule/review.md").read_bytes())
            self.assertEqual(output, (saved / "review.md").read_bytes())
            self.assertEqual({path.name for path in saved.iterdir()}, {
                "demo.json", "incident.matrix.json", "before.rules.yml", "after.rules.yml",
                "queue.test.yml", "capture.json", "review.md", "review.json", "review.xml",
            })

            compare = ["compare", "queue.test.yml", "--before", "before.rules.yml", "--promtool", tool,
                       "--capture-summary", "capture.json", "--timeline-alertname", "QueueBacklog",
                       "--timeline-end", "4m", "--timeline-quiet-through", "4m"]
            candidate = ["--after", "after.rules.yml"]
            coverage = ["--alert-coverage", "all"]
            run(saved, *compare, *candidate)
            replay = run(saved, *compare, *candidate, *coverage, "--json-report", "again.json",
                         "--junit-report", "again.xml", status=1)
            self.assertEqual(replay, output)
            for suffix in ("json", "xml"):
                self.assertEqual((saved / f"review.{suffix}").read_bytes(), (saved / f"again.{suffix}").read_bytes())

            report = json.loads((saved / "review.json").read_bytes())
            for side in ("before", "after"):
                self.assertEqual(report["summary"][side], {"matched": 2, "total": 2})
            self.assertTrue(report["gate"]["passed"])
            self.assertTrue(report["timeline"]["quiet_gate"]["passed"])
            self.assertFalse(report["alert_coverage"]["passed"])
            checks = report["alert_coverage"]["checks"]
            self.assertEqual([(c["alertname"], c["status"], c["rule_count"], c["checkpoints"]) for c in checks], [
                ("CheckoutQueueBacklog", "untested", 1, 0), ("QueueBacklog", "missing_rule", 0, 2),
            ])
            xml = ElementTree.parse(saved / "review.xml").getroot()
            self.assertEqual((xml.get("tests"), xml.get("failures")), ("5", "2"))
            self.assertEqual(len(xml.findall("testsuite[@name='Alert rule coverage']/testcase/failure")), 2)

            # Restoring the old name satisfies all name checks. Positive coverage needs a firing checkpoint too.
            run(saved, *compare, "--after", "before.rules.yml", *coverage)
            run(saved, *compare, "--after", "before.rules.yml", "--alert-coverage", "positive", status=1)

    def test_missing_review_dependency_is_reported_before_export(self):
        with TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, "-E", "-S", CLI, "demo", "--missing-rule",
                                     "--output-dir", "saved"], cwd=directory, capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 2)
            self.assertIn(b"incident-to-promtool[review]", result.stderr)
            self.assertEqual(list(Path(directory).iterdir()), [])
