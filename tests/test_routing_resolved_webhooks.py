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
RESOLVED = "resolved-webhook-loss"
TARGET = "webhook-target-removal"
URL = "https://example.invalid/private-resolution-token"
FILE = "secrets/private-resolution-file"


@unittest.skipUnless(AMTOOL and importlib.util.find_spec("yaml"), "needs amtool and PyYAML")
class ResolvedWebhookTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        alerts = [{"labels": {"severity": level}} for level in ("page", "warning", "page")]
        (self.root / "capture.json").write_text(json.dumps({"alerts": alerts}), encoding="utf-8")

    def config(self, path, pager, triage=(), *, page_receiver="pager"):
        route = {"receiver": "triage", "routes": [{"receiver": page_receiver, "matchers": ['severity="page"']}]}
        receivers = [{"name": "triage", "webhook_configs": list(triage)}, {"name": "pager", "webhook_configs": pager}]
        (self.root / path).write_text(json.dumps({"route": route, "receivers": receivers}), encoding="utf-8")

    def compare(self, *options, gates=(RESOLVED,), status):
        flags = [arg for gate in gates for arg in ("--fail-on", gate)]
        proc = subprocess.run([sys.executable, CLI, "compare-routing", "capture.json", "--before", "before.yml",
                               "--after", "after.yml", "--amtool", AMTOOL, "--format", "json", *flags, *options],
                              cwd=self.root, capture_output=True, text=True, timeout=30)
        for private in ("private-resolution-token", "private-resolution-file"):
            self.assertNotIn(private, proc.stdout + proc.stderr)
        self.assertEqual(proc.returncode, status, proc.stderr or proc.stdout)
        if status == 2:
            self.assertFalse(proc.stdout)
            self.assertTrue(proc.stderr.strip())
            return None
        return json.loads(proc.stdout)

    def test_disabling_resolved_changes_only_the_opt_in_gate(self):
        self.config("before.yml", [{"url": URL}])
        self.config("after.yml", [{"url": URL, "send_resolved": False}])
        previous_gates = ("any-change", "removal", "protected-removal", "integration-removal",
                          "duplicate-match-increase", TARGET)
        legacy = self.compare("--protect-receiver", "pager", gates=previous_gates, status=0)
        self.assertNotIn("resolved_webhook_failures", legacy["summary"])
        self.assertNotIn("resolved_webhook_losses", legacy["webhooks"][0]["alerts"][0])

        report = self.compare(status=1)
        self.assertEqual((report["schema_version"], report["fail_on"]), (1, RESOLVED))
        self.assertEqual(report["summary"], {"alerts": 3, "changed": 0, "removed_from": 0, "resolved_webhook_failures": 2})
        expected = [{"receiver": "pager", "before": 1, "after": 0, "removed": 1}]
        rows = report["webhooks"][0]["alerts"]
        self.assertEqual([r["resolved_webhook_losses"] for r in rows], [expected, [], expected])
        self.assertEqual([r["passed"] for r in rows], [False, True, False])

    def test_enabling_another_target_does_not_compensate_for_a_lost_occurrence(self):
        self.config("before.yml", [{"url": URL}, {"url": URL}, {"url_file": FILE, "send_resolved": False}])
        self.config("after.yml", [{"url": URL, "send_resolved": False}, {"url_file": FILE}, {"url": URL}])
        report = self.compare(gates=(TARGET, RESOLVED), status=1)
        self.assertEqual(report["summary"]["webhook_target_failures"], 0)
        self.assertEqual(report["summary"]["failed_alerts"], 2)
        page, warning, _ = report["webhooks"][0]["alerts"]
        self.assertEqual(page["failed_gates"], [RESOLVED])
        self.assertEqual(page["resolved_webhook_losses"], [{"receiver": "pager", "before": 2, "after": 2, "removed": 1}])
        self.assertTrue(warning["passed"])
        self.assertFalse((self.root / FILE).exists())

    def test_additions_reordering_and_removing_an_already_disabled_target_pass(self):
        self.config("before.yml", [{"url": URL}, {"url_file": FILE}, {"url": URL + "/old", "send_resolved": False}])
        self.config("after.yml", [{"url_file": FILE, "send_resolved": True}, {"url": URL + "/new"}, {"url": URL}])
        report = self.compare(status=0)
        self.assertEqual(report["summary"]["resolved_webhook_failures"], 0)
        self.assertTrue(all(row["resolved_webhook_losses"] == [] for row in report["webhooks"][0]["alerts"]))

    def test_route_loss_and_a_separate_resolution_loss_count_each_alert_once(self):
        # The pager's enabled and disabled hooks remain configured, but pages now match triage.
        pager = [{"url": URL, "send_resolved": False}, {"url_file": FILE}]
        self.config("before.yml", pager, [{"url": URL}])
        self.config("after.yml", pager, [{"url": URL, "send_resolved": False}], page_receiver="triage")
        report = self.compare(gates=(TARGET, RESOLVED), status=1)
        self.assertEqual(report["summary"]["failed_alerts"], 3)
        self.assertEqual(report["summary"]["resolved_webhook_failures"], 3)
        self.assertEqual(report["summary"]["webhook_target_failures"], 2)
        page, warning, repeated = report["webhooks"][0]["alerts"]
        self.assertEqual(page["failed_gates"], [TARGET, RESOLVED])
        self.assertEqual(warning["failed_gates"], [RESOLVED])
        for row, name in ((page, "pager"), (warning, "triage"), (repeated, "pager")):
            self.assertEqual(row["resolved_webhook_losses"], [{"receiver": name, "before": 1, "after": 0, "removed": 1}])

    @unittest.skipUnless(shutil.which("git"), "needs Git")
    def test_git_pinned_yaml_uses_alertmanager_boolean_defaults_and_merge_overrides(self):
        def git(*args):
            return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                                            "-c", "commit.gpgsign=false", *args], cwd=self.root, text=True).strip()

        source = f"""route: {{receiver: pager}}
receivers:
  - name: pager
    webhook_configs:
      - &default {{url_file: '{FILE}'}}
      - {{<<: *default, send_resolved: YES}}
      - {{<<: *default, send_resolved: y}}
      - {{<<: *default, send_resolved: On}}
      - {{<<: *default, send_resolved: true}}
      - {{<<: *default, send_resolved: n}}
      - {{<<: *default, send_resolved: No}}
      - {{<<: *default, send_resolved: OFF}}
      - {{<<: *default, send_resolved: null}}
      - {{<<: *default, send_resolved: ~}}
      - <<: *default
        send_resolved:
"""
        git("init", "--quiet")
        path = self.root / "before.yml"
        path.write_text(source, encoding="utf-8")
        git("add", path.name)
        git("commit", "-qm", "captured routes")
        self.config("after.yml", [{"url_file": FILE, "send_resolved": False}])
        git("add", "after.yml")
        git("commit", "-qm", "disable recovery notification")
        path.unlink()
        (self.root / "after.yml").unlink()
        result = self.compare("--before-ref", "HEAD^", "--after-ref", "HEAD", status=1)
        self.assertEqual(result["before"]["commit"], git("rev-parse", "HEAD^"))
        self.assertEqual(result["after"]["commit"], git("rev-parse", "HEAD"))
        expected = [{"receiver": "pager", "before": 5, "after": 0, "removed": 5}]
        self.assertEqual([row["resolved_webhook_losses"] for row in result["webhooks"][0]["alerts"]], [expected] * 3)
        self.assertFalse((self.root / FILE).exists())

    def test_merges_follow_native_field_order_and_skip_unspecified_flags(self):
        anchors = f"""route: {{receiver: pager}}
receivers:
  - name: templates
    webhook_configs:
      - &disabled {{url: '{URL}', send_resolved: false}}
      - &enabled {{url: '{URL}', send_resolved: &allow true}}
      - &plain {{url: '{URL}'}}
      - &blank {{url: '{URL}', send_resolved: null}}
  - name: pager
    webhook_configs:
"""
        # Alertmanager reads merges at their position in a webhook config. Within a
        # merge sequence the first map supplying the flag wins, including explicit null.
        for before, after in (
            ("{<<: *disabled, send_resolved: *allow}", "{send_resolved: *allow, <<: *disabled}"),
            ("{<<: [*plain, *enabled, *disabled]}", "{<<: [*plain, *disabled, *enabled]}"),
            ("{<<: [*plain, *enabled]}", "{<<: [*plain, *blank, *enabled]}"),
        ):
            with self.subTest(before=before, after=after):
                for path, entry in (("before.yml", before), ("after.yml", after)):
                    (self.root / path).write_text(anchors + f"      - {entry}\n", encoding="utf-8")
                report = self.compare(gates=(TARGET, RESOLVED), status=1)
                for row in report["webhooks"][0]["alerts"]:
                    self.assertEqual(row["failed_gates"], [RESOLVED])
                    self.assertEqual(row["resolved_webhook_losses"],
                                     [{"receiver": "pager", "before": 1, "after": 0, "removed": 1}])

    def test_invalid_native_send_resolved_withholds_configuration_details_and_junit(self):
        self.config("before.yml", [{"url": URL}])
        for value in ("false", 1, "private-resolution-token"):
            with self.subTest(value=value):
                self.config("after.yml", [{"url_file": FILE, "send_resolved": value}])
                self.compare("--junit-report", "invalid.xml", status=2)
                self.assertFalse((self.root / "invalid.xml").exists())
