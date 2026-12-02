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


class OtelDemoTests(unittest.TestCase):
    def cli(self, cwd, *args, status=0):
        env = dict(os.environ, PATH="", PROMTOOL=PROMTOOL or "missing-promtool")
        result = subprocess.run([sys.executable, "-E", "-S", CLI, *args], cwd=cwd, env=env, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, status, result.stderr.decode(errors="replace"))
        return result

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_exported_context_reproduces_corrected_annotations_and_equal_firing_times(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            output = self.cli(root, "demo", "--otel").stdout
            self.assertEqual(output, (ROOT / "demo/otel/review.md").read_bytes())
            self.assertEqual(list(root.iterdir()), [])
            self.assertEqual(self.cli(root, "demo", "--otel", "--output-dir", "cpu replay").stdout, output)
            saved = root / "relocated"
            (root / "cpu replay").rename(saved)
            self.assertEqual({p.name for p in saved.iterdir()}, {
                "demo.json", "incident.matrix.json", "before.rules.yml", "after.rules.yml", "cpu.test.yml",
                "capture.json", "review.md", "review.json", "review.xml",
            })
            self.cli(saved, "demo.json", "--matrix", "incident.matrix.json", "--output", "rebuilt.test.yml")
            self.assertEqual((saved / "rebuilt.test.yml").read_bytes(), (saved / "cpu.test.yml").read_bytes())
            replay = self.cli(saved, "compare", "cpu.test.yml", "--before", "before.rules.yml", "--after", "after.rules.yml",
                              "--promtool", PROMTOOL, "--capture-summary", "capture.json", "--timeline-alertname",
                              "CpuUtilizationHigh", "--timeline-end", "3m", "--timeline-fire-by", "90s",
                              "--json-report", "again.json", "--junit-report", "again.xml")
            self.assertEqual(replay.stdout, output)
            self.assertEqual(output, (saved / "review.md").read_bytes())
            for ext in ("json", "xml"):
                self.assertEqual((saved / f"again.{ext}").read_bytes(), (saved / f"review.{ext}").read_bytes())
            report = json.loads((saved / "review.json").read_bytes())
            self.assertEqual(report["summary"]["fixed"], 1)
            change, = report["fixtures"][0]["changes"]
            self.assertIn("High CPU in checkout (production)", change["before_diagnostic"])
            self.assertIn("https://prometheus.example.invalid/staging/alerts", change["before_diagnostic"])
            group, = report["timeline"]["groups"]
            self.assertEqual(group["before"]["first_firing_offset_ms"], 60000)
            self.assertEqual(group["after"], group["before"])
            xml = ElementTree.parse(saved / "review.xml").getroot()
            self.assertEqual((xml.get("tests"), xml.get("failures")), ("3", "0"))

    def test_conflicting_modes_leave_no_output(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            for options in [("--routing",), ("--candidate-for", "2m"), ("--amtool", "unused")]:
                with self.subTest(options=options):
                    self.cli(root, "demo", "--otel", *options, "--output-dir", "new", status=2)
                    self.assertEqual(list(root.iterdir()), [])
