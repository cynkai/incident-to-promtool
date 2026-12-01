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
class RoutingMultiReportTests(unittest.TestCase):
    def test_overlapping_failures_integration_only_and_passing_duplicate_cleanup(self):
        pager = "<pay|pager>"
        endpoint = "https://private.example.invalid/hook"
        gates = ["duplicate-match-increase", "integration-removal"]
        pager_route = {"receiver": pager, "matchers": ['group="loss"'], "continue": True}
        extra_route = {"receiver": pager, "matchers": ['alertname="both"'], "continue": True}
        cleanup = {"receiver": "audit", "matchers": ['alertname="cleanup"'], "continue": True}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name, routes, count in (("before", [pager_route, cleanup, cleanup], 2),
                                        ("after", [pager_route, extra_route, cleanup], 1)):
                config = {"route": {"receiver": "default", "routes": routes},
                          "receivers": [{"name": "default"}, {"name": "audit"},
                                        {"name": pager, "webhook_configs": [{"url": endpoint}] * count}]}
                (root / f"{name}.yml").write_text(json.dumps(config))
            labels = [{"alertname": "both", "group": "loss"}, {"alertname": "reduce<&", "group": "loss"},
                      {"alertname": "cleanup"}, {"alertname": "unchanged"}]
            (root / "capture.json").write_text(json.dumps({"alerts": [{"labels": row} for row in labels]}))
            result = subprocess.run([sys.executable, CLI, "compare-routing", "capture.json",
                                     "--before", "before.yml", "--after", "after.yml", "--amtool", AMTOOL,
                                     "--fail-on", gates[0], "--fail-on", gates[1],
                                     "--changed-only", "--junit-report", "report.xml"], cwd=root,
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 1, result.stderr or result.stdout)
            xml = (root / "report.xml").read_bytes()

        self.assertNotIn(pager, result.stdout)
        self.assertNotIn(endpoint, result.stdout)
        self.assertNotIn(endpoint.encode(), xml)
        markdown = unescape(result.stdout)
        self.assertIn("2 of 4 alerts failed at least one gate", markdown)
        self.assertIn(f"| <code>{gates[0]}</code> | 1 |\n| <code>{gates[1]}</code> | 2 |", markdown)
        rows = [line for line in markdown.splitlines() if line.startswith(("| 1 |", "| 2 |", "| 3 |", "| 4 |"))]
        self.assertEqual(len(rows), 3)
        self.assertLess(rows[0].index(gates[0]), rows[0].index(gates[1]))
        self.assertIn(f'"{pager}" 1 → 2', rows[0])
        self.assertIn(f'"{pager}" webhook_configs 2 → 1', rows[1])
        self.assertIn(gates[1], rows[1])
        self.assertNotIn(gates[0], rows[1])
        self.assertIn("Pass", rows[2])
        self.assertIn('"audit" × 2', rows[2])
        self.assertIn('"audit" × 1', rows[2])

        document = ElementTree.fromstring(xml)
        suite = document.find("testsuite")
        for element in (document, suite):
            self.assertEqual((element.get("tests"), element.get("failures")), ("4", "2"))
        prop = suite.find("./properties/property[@name='fail_on']")
        self.assertEqual(json.loads(prop.get("value")), gates)
        both, reduction, cleanup_case, unchanged = suite.findall("testcase")
        failures = suite.findall("./testcase/failure")
        self.assertEqual(failures, [both.find("failure"), reduction.find("failure")])
        message = failures[0].get("message")
        self.assertLess(message.index(gates[0]), message.index(gates[1]))
        self.assertIn(f'"{pager}" 1 → 2', message)
        self.assertIn(f'"{pager}" webhook_configs 2 → 1', message)
        self.assertEqual(json.loads(failures[0].text)["failed_gates"], gates)
        self.assertIn("reduce<&", reduction.get("name"))
        self.assertEqual(json.loads(failures[1].text)["failed_gates"], [gates[1]])
        self.assertEqual(json.loads(cleanup_case.findtext("system-out"))["failed_gates"], [])
        self.assertEqual(list(unchanged), [])
