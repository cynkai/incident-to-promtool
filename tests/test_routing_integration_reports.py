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

    def test_replacement_and_lost_receiver_show_only_target_counts(self):
        pager = "pay<&pager>"
        old_url, new_url = "https://example.invalid/old-secret", "https://example.invalid/new-secret"
        target_file = "private-directory/notification-target"
        route = {"receiver": pager, "matchers": ['team="payments"']}
        audit = {"receiver": "audit", "matchers": ['team="reviews"']}
        alerts = [{"labels": {"team": name}} for name in ("payments", "reviews", "unchanged")]
        target_gate = "webhook-target-removal"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "capture.json").write_text(json.dumps({"alerts": alerts}))
            for path, routes, url in (("before.yml", [route, audit], old_url), ("after.yml", [route], new_url)):
                config = {"route": {"receiver": "default", "routes": routes}, "receivers": [
                    {"name": "default"}, {"name": pager, "webhook_configs": [{"url": url}]},
                    {"name": "audit", "webhook_configs": [{"url_file": target_file}] * 2},
                ]}
                (root / path).write_text(json.dumps(config))
            for gates, name in (([target_gate], "single"), ([target_gate, "removal"], "combined")):
                with self.subTest(gates=gates):
                    flags = [arg for gate in gates for arg in ("--fail-on", gate)]
                    xml = root / (name + ".xml")
                    result = subprocess.run([sys.executable, CLI, "compare-routing", "capture.json", "--before",
                                             "before.yml", "--after", "after.yml", "--amtool", AMTOOL, *flags,
                                             "--changed-only", "--junit-report", xml], cwd=root,
                                            capture_output=True, text=True, timeout=30)
                    self.assertEqual(result.returncode, 1, result.stderr or result.stdout)
                    document = xml.read_text()
                    for value in (old_url, new_url, target_file):
                        self.assertNotIn(value, result.stdout + result.stderr + document)
                    self.assertNotIn(pager, result.stdout)
                    markdown = unescape(result.stdout)
                    self.assertIn("2 of 3 alerts lost at least one baseline webhook target", markdown)
                    rows = [line for line in markdown.splitlines() if line.startswith(("| 1 |", "| 2 |", "| 3 |"))]
                    cases = ElementTree.fromstring(document)
                    self.assertEqual((cases.get("tests"), cases.get("failures")), ("3", "2"))
                    failures = cases.findall(".//failure")
                    self.assertEqual(len(rows), 2)
                    self.assertEqual(len(failures), 2)
                    for row, failure, receiver, before, after in zip(rows, failures, [pager, "audit"], [1, 2], [1, 0], strict=True):
                        noun = "target" if before == 1 else "targets"
                        detail = f'"{receiver}" lost {before} baseline webhook {noun} ({before} before, {after} after)'
                        self.assertIn(detail, row)
                        self.assertIn(detail, failure.get("message"))
                        evidence = json.loads(failure.text)
                        self.assertEqual(evidence["webhook_target_losses"],
                                         [{"receiver": receiver, "before": before, "after": after, "removed": before}])
                        if len(gates) > 1:
                            self.assertEqual(evidence["failed_gates"], gates if receiver == "audit" else [target_gate])
                        else:
                            self.assertEqual(failure.get("type"), target_gate)

    def test_enabled_target_switch_with_equal_totals_shows_the_resolved_loss(self):
        gate = "resolved-webhook-loss"
        receiver = "<oncall&>"
        endpoint = "https://alerts.example.invalid/private"
        path_reference = "private/webhook-url"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            alerts = [{"labels": {"severity": severity}} for severity in ("page", "warning")]
            (root / "capture.json").write_text(json.dumps({"alerts": alerts}))
            for name, enabled in (("before.yml", True), ("after.yml", False)):
                config = {
                    "route": {"receiver": "triage", "routes": [
                        {"receiver": receiver, "matchers": ['severity="page"']},
                    ]},
                    "receivers": [{"name": "triage"}, {"name": receiver, "webhook_configs": [
                        {"url": endpoint, "send_resolved": enabled},
                        {"url_file": path_reference, "send_resolved": not enabled},
                    ]}],
                }
                (root / name).write_text(json.dumps(config))
            for gates in ((gate,), ("webhook-target-removal", gate)):
                with self.subTest(gates=gates):
                    xml = root / f"report-{len(gates)}.xml"
                    flags = [arg for selected in gates for arg in ("--fail-on", selected)]
                    proc = subprocess.run([sys.executable, CLI, "compare-routing", "capture.json", "--before",
                                           "before.yml", "--after", "after.yml", "--amtool", AMTOOL, *flags,
                                           "--changed-only", "--junit-report", xml], cwd=root,
                                          capture_output=True, text=True, timeout=30)
                    self.assertEqual(proc.returncode, 1, proc.stderr or proc.stdout)
                    document = xml.read_text()
                    for secret in (endpoint, path_reference):
                        self.assertNotIn(secret, proc.stdout + proc.stderr + document)
                    self.assertNotIn(receiver, proc.stdout)
                    markdown = unescape(proc.stdout)
                    self.assertIn("1 of 2 alerts lost resolved notifications", markdown)
                    self.assertIn("Webhooks losing resolved notifications", markdown)
                    self.assertNotIn("| 2 |", markdown)
                    detail = (f'"{receiver}" lost resolved notifications on 1 baseline webhook target '
                              "(1 enabled before, 1 enabled after)")
                    self.assertIn(detail, markdown)
                    suites = ElementTree.fromstring(document)
                    self.assertEqual((suites.get("tests"), suites.get("failures")), ("2", "1"))
                    failure, = suites.findall(".//failure")
                    self.assertIn(detail, failure.get("message"))
                    row = json.loads(failure.text)
                    self.assertEqual(row["resolved_webhook_losses"],
                                     [{"receiver": receiver, "before": 1, "after": 1, "removed": 1}])
                    if len(gates) == 2:
                        self.assertEqual(row["failed_gates"], [gate])
                        self.assertEqual(row["webhook_target_losses"], [])
                    else:
                        self.assertEqual(failure.get("type"), gate)
