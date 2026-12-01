import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


CLI = Path(__file__).resolve().parents[1] / "incident_to_promtool.py"
AMTOOL = shutil.which(os.environ.get("AMTOOL", "amtool"))
PRIVATE_URL = "https://relay.example.invalid/private-hook-id"
PRIVATE_KEY = "private-test-integration-key"
HOOK = {"url": PRIVATE_URL}
PAGERDUTY = {"routing_key": PRIVATE_KEY}


@unittest.skipUnless(AMTOOL and importlib.util.find_spec("yaml"), "needs amtool and PyYAML")
class RoutingIntegrationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.webhook("page", "warning", "page")

    def webhook(self, *severities):
        alerts = [{"labels": {"alertname": "PaymentError", "severity": level}} for level in severities]
        (self.root / "capture.json").write_text(json.dumps({"alerts": alerts}))

    def config(self, name, receivers, page_routes=("pager",)):
        routes = [{"receiver": receiver, "continue": True, "matchers": ['severity="page"']}
                  for receiver in page_routes]
        data = {"route": {"receiver": "triage", "routes": routes},
                "receivers": [{"name": label, **fields} for label, fields in receivers.items()]}
        (self.root / name).write_text(json.dumps(data))

    def cli(self, *options, status=0, gate="integration-removal"):
        proc = subprocess.run([sys.executable, CLI, "compare-routing", "capture.json", "--before", "before.yml",
                               "--after", "after.yml", "--amtool", AMTOOL, "--format", "json", "--fail-on", gate,
                               *options], cwd=self.root, capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, status, proc.stderr or proc.stdout)
        for private in (PRIVATE_URL, PRIVATE_KEY):
            self.assertNotIn(private, proc.stdout)
            self.assertNotIn(private, proc.stderr)
        if status == 2:
            self.assertEqual(proc.stdout, "")
            self.assertTrue(proc.stderr.strip())
            return None
        return json.loads(proc.stdout)

    def test_unchanged_receiver_set_can_lose_two_types_on_each_page(self):
        self.config("before.yml", {"triage": {}, "pager": {"webhook_configs": [HOOK, HOOK],
                                                          "pagerduty_configs": [PAGERDUTY]}})
        self.config("after.yml", {"triage": {}, "pager": {"webhook_configs": [HOOK]}})
        report = self.cli(status=1)
        self.assertFalse(report["passed"])
        self.assertEqual(report["summary"], {"alerts": 3, "changed": 0, "removed_from": 0,
                                             "integration_reductions": 2, "integration_failures": 2})
        expected = [{"receiver": "pager", "integration": "pagerduty_configs", "before": 1, "after": 0},
                    {"receiver": "pager", "integration": "webhook_configs", "before": 2, "after": 1}]
        page, warning, repeated = report["webhooks"][0]["alerts"]
        for row in (page, repeated):
            self.assertEqual(row["integration_reductions"], expected)
            self.assertEqual(row["before_receivers"], row["after_receivers"])
            self.assertFalse(row["changed"])
            self.assertFalse(row["passed"])
        self.assertTrue(warning["passed"])
        self.assertEqual(warning["integration_reductions"], [])
        for gate in ("any-change", "removal", "protected-removal"):
            with self.subTest(gate=gate):
                options = ["--protect-receiver", "pager"] if gate == "protected-removal" else []
                legacy = self.cli(*options, gate=gate)
                self.assertTrue(legacy["passed"])
                self.assertNotIn("integration_failures", legacy["summary"])
                self.assertNotIn("integration_reductions", legacy["webhooks"][0]["alerts"][0])

    def test_new_type_does_not_offset_loss_even_when_total_is_constant(self):
        self.config("before.yml", {"triage": {}, "pager": {"webhook_configs": [HOOK, HOOK]}})
        self.config("after.yml", {"triage": {}, "pager": {"webhook_configs": [HOOK],
                                                         "pagerduty_configs": [PAGERDUTY]}})
        page = self.cli(status=1)["webhooks"][0]["alerts"][0]
        self.assertEqual(page["integration_reductions"],
                         [{"receiver": "pager", "integration": "webhook_configs", "before": 2, "after": 1}])

    def test_equal_count_endpoint_edits_additions_and_unmatched_receivers_pass(self):
        self.config("before.yml", {"triage": {}, "pager": {"webhook_configs": [HOOK]},
                                   "retired": {"pagerduty_configs": [PAGERDUTY]}})
        self.config("after.yml", {"triage": {}, "pager": {"webhook_configs": [{"url": "https://new.example.invalid"}],
                                                         "pagerduty_configs": [PAGERDUTY]}, "audit": {}},
                    ("pager", "audit"))
        report = self.cli()
        self.assertTrue(report["passed"])
        self.assertEqual(report["summary"], {"alerts": 3, "changed": 2, "removed_from": 0,
                                             "integration_reductions": 0, "integration_failures": 0})
        self.assertTrue(all(row["integration_reductions"] == [] for row in report["webhooks"][0]["alerts"]))

    def test_receiver_loss_alone_fails_and_overlap_counts_affected_alerts_once(self):
        self.config("before.yml", {"triage": {}, "pager": {"webhook_configs": [HOOK]}, "audit": {}},
                    ("pager", "audit"))
        for hooks, reduced in (([HOOK], 0), ([], 2)):
            with self.subTest(retained_hooks=len(hooks)):
                self.config("after.yml", {"triage": {}, "pager": {"webhook_configs": hooks}})
                report = self.cli(status=1)
                self.assertEqual(report["summary"], {"alerts": 3, "changed": 2, "removed_from": 2,
                                                     "integration_reductions": reduced, "integration_failures": 2})
                page = report["webhooks"][0]["alerts"][0]
                self.assertEqual(page["removed_receivers"], ["audit"])
                self.assertFalse(page["passed"])
                self.assertEqual([r["receiver"] for r in page["integration_reductions"]], ["pager"] if reduced else [])

    @unittest.skipUnless(shutil.which("git"), "needs Git")
    def test_pinned_configs_count_inherited_lists_and_explicit_null(self):
        def git(*args):
            return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                                            "-c", "commit.gpgsign=false", *args], cwd=self.root, text=True).strip()

        config = f"""route: {{receiver: pager}}
receivers:
  - &template
    name: unused
    webhook_configs:
      - &hook {{url: '{PRIVATE_URL}'}}
      - *hook
  - <<: *template
    name: pager
"""
        git("init", "--quiet")
        for name, extra in (("before.yml", ""), ("after.yml", "    webhook_configs: null\n")):
            (self.root / name).write_text(config + extra)
            git("add", name)
            git("commit", "-qm", name)
        for name in ("before.yml", "after.yml"):
            (self.root / name).write_text("invalid working tree data")
        report = self.cli("--before-ref", "HEAD^", "--after-ref", "HEAD", status=1)
        self.assertEqual(report["before"]["commit"], git("rev-parse", "HEAD^"))
        self.assertEqual(report["after"]["commit"], git("rev-parse", "HEAD"))
        expected = [{"receiver": "pager", "integration": "webhook_configs", "before": 2, "after": 0}]
        self.assertEqual([r["integration_reductions"] for r in report["webhooks"][0]["alerts"]], [expected] * 3)

    def test_invalid_native_integration_writes_no_report_or_endpoint(self):
        self.config("before.yml", {"triage": {}, "pager": {"webhook_configs": [HOOK]}})
        self.config("after.yml", {"triage": {}, "pager": {"webhook_configs": [{"url": PRIVATE_URL + "%zz"}]}})
        self.cli("--junit-report", "result.xml", status=2)
        self.assertFalse((self.root / "result.xml").exists())
