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
GATE = "duplicate-match-increase"


@unittest.skipUnless(AMTOOL and importlib.util.find_spec("yaml"), "needs amtool and PyYAML")
class RoutingDuplicateMatchTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.capture("page", "warning")

    def capture(self, *severities):
        alerts = [{"labels": {"severity": severity}} for severity in severities]
        (self.root / "capture.json").write_text(json.dumps({"alerts": alerts}), encoding="utf-8")

    def config(self, path, page_receivers):
        routes = [{"receiver": name, "continue": True, "matchers": ['severity="page"']}
                  for name in page_receivers]
        config = {"route": {"receiver": "triage", "routes": routes},
                  "receivers": [{"name": name} for name in sorted({"triage", *page_receivers})]}
        (self.root / path).write_text(json.dumps(config), encoding="utf-8")

    def compare(self, *options, gate=GATE, fmt="json", status=0):
        result = subprocess.run([sys.executable, CLI, "compare-routing", "capture.json", "--before", "before.yml",
                                 "--after", "after.yml", "--fail-on", gate, "--amtool", AMTOOL, "--format", fmt,
                                 *options], cwd=self.root, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, status, result.stderr or result.stdout)
        if status == 2:
            self.assertEqual(result.stdout, "")
            self.assertTrue(result.stderr.strip())
        return result.stdout

    def test_two_increases_on_one_alert_count_once_and_repeated_alerts_stay_separate(self):
        self.capture("page", "warning", "page")
        self.config("before.yml", ["pager", "audit", "pager"])
        self.config("after.yml", ["pager", "pager", "audit", "pager", "audit"])
        report = json.loads(self.compare(status=1))
        self.assertEqual(report["summary"], {"alerts": 3, "changed": 0, "removed_from": 0, "duplicate_match_increases": 2})
        self.assertFalse(report["passed"])
        page, warning, repeated = report["webhooks"][0]["alerts"]
        for row in (page, repeated):
            self.assertFalse(row["passed"])
            self.assertEqual(list(row["before_match_counts"].items()), [("audit", 1), ("pager", 2)])
            self.assertEqual(list(row["after_match_counts"].items()), [("audit", 2), ("pager", 3)])
            self.assertEqual(row["before_receivers"], ["audit", "pager"])
            self.assertEqual(row["after_receivers"], ["audit", "pager"])
            self.assertEqual(row["duplicate_match_increases"], [{"receiver": "audit", "before": 1, "after": 2},
                                                               {"receiver": "pager", "before": 2, "after": 3}])
        self.assertTrue(warning["passed"])
        self.assertEqual(warning["before_match_counts"], {"triage": 1})
        self.assertEqual(warning["after_match_counts"], {"triage": 1})
        self.assertEqual(warning["duplicate_match_increases"], [])

    def test_first_match_existing_duplicates_and_decreases(self):
        for before, after, fails in [(0, 1, False), (0, 2, True), (2, 2, False), (2, 1, False), (2, 0, False)]:
            with self.subTest(before=before, after=after):
                self.config("before.yml", ["audit"] + ["pager"] * before)
                self.config("after.yml", ["audit"] + ["pager"] * after)
                report = json.loads(self.compare(status=int(fails)))
                page = report["webhooks"][0]["alerts"][0]
                self.assertEqual(page["before_match_counts"].get("pager", 0), before)
                self.assertEqual(page["after_match_counts"].get("pager", 0), after)
                self.assertEqual(page["changed"], bool(before) != bool(after))
                increases = [{"receiver": "pager", "before": before, "after": after}] if fails else []
                self.assertEqual(page["duplicate_match_increases"], increases)
                self.assertEqual(report["summary"]["duplicate_match_increases"], int(fails))
                self.assertEqual(report["passed"], not fails)

    def test_inherited_duplicate_is_visible_in_changed_only_and_junit(self):
        self.config("before.yml", ["pager"])
        (self.root / "after.yml").write_text("""route:
  receiver: triage
  routes:
    - receiver: pager
      matchers: ['severity="page"']
      routes:
        - matchers: ['severity="page"']
          continue: true
        - matchers: ['severity="page"']
receivers: [{name: triage}, {name: pager}]
""", encoding="utf-8")
        markdown = unescape(self.compare("--changed-only", "--junit-report", "report.xml", fmt="markdown", status=1))
        alert_rows = [line for line in markdown.splitlines() if line.startswith(("| 1 |", "| 2 |"))]
        self.assertEqual(len(alert_rows), 1)
        self.assertIn("pager", alert_rows[0])
        self.assertIn("1 → 2", alert_rows[0])
        self.assertIn("Fail", alert_rows[0])
        junit = ElementTree.parse(self.root / "report.xml").getroot()
        self.assertEqual((junit.get("tests"), junit.get("failures")), ("2", "1"))
        page, warning = junit.findall("./testsuite/testcase")
        failure = page.find("failure")
        self.assertEqual(failure.get("type"), GATE)
        self.assertIn("1 → 2", failure.get("message"))
        self.assertEqual(json.loads(failure.text)["after_match_counts"], {"pager": 2})
        self.assertIsNone(warning.find("failure"))

    def test_set_based_gates_preserve_distinct_names_and_report_shape(self):
        self.config("before.yml", ["pager"])
        self.config("after.yml", ["pager", "pager"])
        for gate in ("any-change", "removal", "protected-removal", "integration-removal"):
            with self.subTest(gate=gate):
                options = ["--protect-receiver", "pager"] if gate == "protected-removal" else []
                report = json.loads(self.compare(*options, gate=gate))
                self.assertTrue(report["passed"])
                self.assertEqual(report["summary"]["changed"], 0)
                self.assertNotIn("duplicate_match_increases", report["summary"])
                row = report["webhooks"][0]["alerts"][0]
                self.assertEqual(row["after_receivers"], ["pager"])
                for key in ("before_match_counts", "after_match_counts", "duplicate_match_increases"):
                    self.assertNotIn(key, row)

    @unittest.skipUnless(shutil.which("git"), "needs Git")
    def test_git_pinned_capture_and_configs_ignore_the_working_copy(self):
        def git(*args):
            return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                                            "-c", "commit.gpgsign=false", *args], cwd=self.root, text=True).strip()

        git("init", "--quiet")
        self.config("before.yml", ["pager"])
        git("add", "before.yml", "capture.json")
        git("commit", "-qm", "baseline")
        self.config("after.yml", ["pager", "pager"])
        git("add", "after.yml")
        git("commit", "-qm", "second matching route")
        for name in ("before.yml", "after.yml", "capture.json"):
            (self.root / name).write_text("invalid working copy", encoding="utf-8")
        report = json.loads(self.compare("--before-ref", "HEAD^", "--after-ref", "HEAD", "--webhook-ref", "HEAD^",
                                         status=1))
        self.assertEqual(report["webhooks"][0]["commit"], git("rev-parse", "HEAD^"))
        self.assertEqual(report["after"]["commit"], git("rev-parse", "HEAD"))
        self.assertEqual(report["summary"]["duplicate_match_increases"], 1)

    def test_invalid_native_configuration_does_not_publish_a_partial_verdict(self):
        self.config("before.yml", ["pager"])
        (self.root / "after.yml").write_text("route: {receiver: missing}\nreceivers: [{name: pager}]\n")
        self.compare("--junit-report", "bad.xml", status=2)
        self.assertFalse((self.root / "bad.xml").exists())
