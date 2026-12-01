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
TARGET = "webhook-target-removal"
URL = "https://example.invalid/private-page-token"
BACKUP = "https://example.invalid/private-backup-token"
FILE = "secrets/private-url-file"
TOKEN = "private-authorization-token"


@unittest.skipUnless(AMTOOL and importlib.util.find_spec("yaml"), "needs amtool and PyYAML")
class WebhookTargetTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        alerts = [{"labels": {"severity": severity}} for severity in ("page", "warning", "page")]
        (self.root / "capture.json").write_text(json.dumps({"alerts": alerts}), encoding="utf-8")

    def config(self, path, targets, *, page_routes=("pager",)):
        children = [{"receiver": name, "matchers": ['severity="page"'], "continue": True} for name in page_routes]
        config = {"route": {"receiver": "triage", "routes": children},
                  "receivers": [{"name": name, "webhook_configs": hooks} for name, hooks in targets.items()]}
        (self.root / path).write_text(json.dumps(config), encoding="utf-8")

    def compare(self, *args, status, gate=TARGET):
        proc = subprocess.run([sys.executable, CLI, "compare-routing", "capture.json", "--before", "before.yml",
                               "--after", "after.yml", "--amtool", AMTOOL, "--format", "json",
                               "--fail-on", gate, *args], cwd=self.root, capture_output=True, text=True, timeout=30)
        for private in ("private-page-token", "private-backup-token", "private-url-file", TOKEN):
            self.assertNotIn(private, proc.stdout + proc.stderr)
        self.assertEqual(proc.returncode, status, proc.stderr or proc.stdout)
        if status == 2:
            self.assertFalse(proc.stdout)
            self.assertTrue(proc.stderr.strip())
            return
        return json.loads(proc.stdout)

    def test_replacement_at_two_receivers_counts_the_affected_alert_once(self):
        # Swapping targets between two receivers keeps both the global target list and per-receiver counts.
        self.config("before.yml", {"triage": [], "pager": [{"url": URL}], "audit": [{"url": BACKUP}]},
                    page_routes=("pager", "audit"))
        self.config("after.yml", {"triage": [], "pager": [{"url": BACKUP}], "audit": [{"url": URL}]},
                    page_routes=("pager", "audit"))
        old = self.compare("--fail-on", "any-change", "--fail-on", "removal", "--fail-on", "protected-removal",
                           "--protect-receiver", "pager", "--fail-on", "duplicate-match-increase",
                           gate="integration-removal", status=0)
        self.assertEqual(old["summary"]["failed_alerts"], 0)
        self.assertNotIn("webhook_target_failures", old["summary"])
        report = self.compare(status=1)
        self.assertEqual((report["schema_version"], report["fail_on"]), (1, TARGET))
        self.assertEqual(report["summary"], {"alerts": 3, "changed": 0, "removed_from": 0, "webhook_target_failures": 2})
        expected = [{"receiver": name, "before": 1, "after": 1, "removed": 1} for name in ("audit", "pager")]
        page, warning, repeated = report["webhooks"][0]["alerts"]
        for row in (page, repeated):
            self.assertEqual(row["webhook_target_losses"], expected)
            self.assertFalse(row["passed"])
        self.assertEqual(warning["webhook_target_losses"], [])
        self.assertTrue(warning["passed"])

    def test_occurrence_counts_detect_duplicate_removal_and_treat_url_and_file_separately(self):
        before = [{"url": URL}, {"url": URL}, {"url_file": FILE}]
        self.config("before.yml", {"triage": [], "pager": before})
        for hooks, removed in (([{"url_file": FILE}, {"url": BACKUP}, {"url": URL}], 1),
                               ([{"url_file": FILE}, {"url_file": URL}, {"url_file": URL}], 2),
                               ([{"url": URL}], 2)):
            with self.subTest(after_count=len(hooks), removed=removed):
                self.config("after.yml", {"triage": [], "pager": hooks})
                report = self.compare("--fail-on", "integration-removal", status=1)
                self.assertEqual(report["schema_version"], 2)
                self.assertEqual(report["summary"]["failed_alerts"], 2)
                row = report["webhooks"][0]["alerts"][0]
                failures = [TARGET] if len(hooks) == 3 else [TARGET, "integration-removal"]
                self.assertEqual(row["failed_gates"], failures)
                self.assertEqual(row["webhook_target_losses"],
                                 [{"receiver": "pager", "before": 3, "after": len(hooks), "removed": removed}])

    def test_reorder_additions_auth_edits_and_losses_on_unused_receivers_pass(self):
        self.config("before.yml", {"triage": [], "pager": [{"url_file": FILE}, {"url": URL}], "idle": [{"url": BACKUP}]})
        with_auth = {"url": URL, "http_config": {"authorization": {"credentials": TOKEN}}, "send_resolved": False}
        self.config("after.yml", {"triage": [], "pager": [with_auth, {"url": BACKUP}, {"url_file": FILE}]})
        report = self.compare(status=0)
        self.assertEqual(report["summary"]["webhook_target_failures"], 0)
        self.assertTrue(all(row["webhook_target_losses"] == [] for row in report["webhooks"][0]["alerts"]))

    def test_receiver_still_declared_but_no_longer_matched(self):
        for hooks in ([], [{"url_file": FILE}, {"url": URL}]):
            with self.subTest(targets=len(hooks)):
                receivers = {"triage": [], "pager": hooks, "audit": [{"url": URL}]}
                self.config("before.yml", receivers)
                self.config("after.yml", receivers, page_routes=("audit",))
                report = self.compare(status=int(bool(hooks)))
                row = report["webhooks"][0]["alerts"][0]
                self.assertEqual(row["removed_receivers"], ["pager"])
                expected = [{"receiver": "pager", "before": 2, "after": 0, "removed": 2}] if hooks else []
                self.assertEqual(row["webhook_target_losses"], expected)
                self.assertEqual(row["passed"], not hooks)

    @unittest.skipUnless(shutil.which("git"), "needs Git")
    def test_git_pinned_yaml_merge_keeps_inherited_file_references_without_reading_them(self):
        def git(*args):
            return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                                            "-c", "commit.gpgsign=false", *args], cwd=self.root, text=True).strip()

        git("init", "--quiet")
        config = f"""route: {{receiver: pager}}
receivers:
  - &template
    name: unused
    webhook_configs:
      - &file {{url_file: '{FILE}'}}
      - *file
      - {{url: '{URL}'}}
  - <<: *template
    name: pager
"""
        for path, extra in (("before.yml", ""), ("after.yml", "    webhook_configs: [*file]\n")):
            (self.root / path).write_text(config + extra, encoding="utf-8")
            git("add", path)
            git("commit", "-qm", path)
            (self.root / path).unlink()
        report = self.compare("--before-ref", "HEAD^", "--after-ref", "HEAD", status=1)
        self.assertEqual(report["before"]["commit"], git("rev-parse", "HEAD^"))
        self.assertEqual(report["after"]["commit"], git("rev-parse", "HEAD"))
        self.assertFalse((self.root / FILE).exists())
        expected = [{"receiver": "pager", "before": 3, "after": 1, "removed": 2}]
        self.assertEqual([row["webhook_target_losses"] for row in report["webhooks"][0]["alerts"]], [expected] * 3)

    def test_yaml_and_native_errors_leave_no_report_or_raw_target(self):
        self.config("before.yml", {"triage": [], "pager": [{"url": URL}]})
        for invalid in (f"route: [{{{URL}: {TOKEN}}}\n",
                        json.dumps({"route": {"receiver": "pager"}, "receivers": [
                            {"name": "pager", "webhook_configs": [{"url": URL + "%zz", "url_file": FILE}]}]})):
            with self.subTest(parser="yaml" if invalid.startswith("route:") else "amtool"):
                (self.root / "after.yml").write_text(invalid, encoding="utf-8")
                self.compare("--junit-report", "result.xml", status=2)
                self.assertFalse((self.root / "result.xml").exists())
