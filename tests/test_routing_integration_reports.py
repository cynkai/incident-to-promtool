from html import unescape
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from xml.etree import ElementTree


CLI = Path(__file__).resolve().parents[1] / "incident_to_promtool.py"
AMTOOL = shutil.which(os.environ.get("AMTOOL", "amtool"))


@unittest.skipUnless(AMTOOL and importlib.util.find_spec("yaml"), "needs amtool and PyYAML")
class RoutingIntegrationReportTests(unittest.TestCase):
    def test_reduction_is_visible_with_or_without_a_removed_receiver(self):
        pager = "<pay|pager>"
        endpoint = "https://private.example.invalid/hook"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = {
                "route": {"receiver": "triage", "routes": [
                    {"receiver": pager, "matchers": ['severity="page"'], "continue": True},
                    {"receiver": "audit", "matchers": ['team="finance"']},
                ]},
                "receivers": [{"name": pager, "webhook_configs": [{"url": endpoint}, {"url": endpoint}]},
                              {"name": "audit"}, {"name": "triage"}],
            }
            (root / "before.yml").write_text(json.dumps(config))
            config["receivers"][0]["webhook_configs"].pop()
            config["route"]["routes"].pop()
            (root / "after.yml").write_text(json.dumps(config))
            labels = [{"severity": "page"}, {"severity": "page", "team": "finance"}, {"severity": "warning"}]
            (root / "capture.json").write_text(json.dumps({"alerts": [{"labels": row} for row in labels]}))

            result = subprocess.run([
                sys.executable, CLI, "compare-routing", "capture.json", "--before", "before.yml", "--after", "after.yml",
                "--amtool", AMTOOL, "--fail-on", "integration-removal", "--changed-only", "--junit-report", "result.xml",
            ], cwd=root, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 1, result.stderr or result.stdout)
            xml = (root / "result.xml").read_bytes()

        self.assertNotIn(endpoint, result.stdout)
        self.assertNotIn(endpoint.encode(), xml)
        self.assertNotIn(pager, result.stdout)
        markdown = unescape(result.stdout)
        self.assertIn("1 of 3 alerts changed receivers", markdown)
        self.assertIn("2 of 3 alerts matched a retained receiver", markdown)
        rows = [line for line in markdown.splitlines() if line.startswith(("| 1 |", "| 2 |", "| 3 |"))]
        self.assertEqual(len(rows), 2)
        for index, line in enumerate(rows, 1):
            self.assertTrue(line.startswith(f"| {index} |"))
            self.assertIn(f'"{pager}" webhook_configs 2 → 1', line)
            self.assertTrue(line.endswith("| Fail |"))

        document = ElementTree.fromstring(xml)
        self.assertEqual((document.get("tests"), document.get("failures")), ("3", "2"))
        cases = document.findall("./testsuite/testcase")
        self.assertEqual([case.find("failure") is not None for case in cases], [True, True, False])
        for case in cases[:2]:
            failure = case.find("failure")
            self.assertIn(f'"{pager}" webhook_configs 2 → 1', failure.get("message"))
            self.assertEqual(failure.get("type"), "integration-removal")
            self.assertEqual(json.loads(failure.text)["integration_reductions"][0]["after"], 1)
        self.assertIn("audit", cases[1].find("failure").get("message"))
