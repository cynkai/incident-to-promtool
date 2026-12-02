import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "incident_to_promtool.py"
AMTOOL = shutil.which(os.environ.get("AMTOOL", "amtool"))
GRAFANA = ("--input-format", "grafana-webhook")


class GrafanaWebhookTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "contact point.json"
        self.output = self.root / "prepared.json"
        # The default Grafana Webhook contact point includes per-alert labels and separate group data.
        self.labels = [{"alertname": "PaymentErrorsHigh", "severity": severity, "team": "blue"}
                       for severity in ("page", "warning")]
        self.payload = {
            "version": "1", "truncatedAlerts": 0, "receiver": "private-contact-point", "orgId": 17,
            "status": "firing", "title": "private-title", "message": "private-message", "state": "alerting",
            "commonLabels": {"team": "blue"}, "groupLabels": {"team": "red"},
            "alerts": [{"status": "firing", "labels": labels, "annotations": {"summary": "private-summary"},
                        "values": {"B": 17.5}, "dashboardURL": "https://example.invalid/private-dashboard",
                        "silenceURL": "https://example.invalid/private-silence"} for labels in self.labels],
        }
        self.source.write_text(json.dumps(self.payload), encoding="utf-8")

    def cli(self, *args, stdin=None, status=0, no_site=False):
        command = [sys.executable, *(["-S"] if no_site else []), CLI, *args]
        result = subprocess.run(command, cwd=self.root, input=stdin, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, status, result.stderr)
        self.assertNotIn(b"private-", result.stdout + result.stderr)
        return result

    def test_file_and_stdin_keep_only_per_alert_labels_in_order(self):
        payload = {**self.payload, "alerts": [*self.payload["alerts"], self.payload["alerts"][0]]}
        raw = json.dumps(payload).encode()
        self.source.write_bytes(raw)
        result = self.cli("prepare-routing-capture", "-", *GRAFANA, stdin=raw, no_site=True)
        self.assertEqual(json.loads(result.stdout), {
            "version": "4", "alerts": [{"labels": labels} for labels in [*self.labels, self.labels[0]]],
        })
        self.cli("prepare-routing-capture", self.source, *GRAFANA, "--output", self.output, no_site=True)
        self.assertEqual(self.output.read_bytes(), result.stdout)
        self.assertEqual(self.cli("prepare-routing-capture", self.output, no_site=True).stdout, result.stdout)

    @unittest.skipUnless(importlib.util.find_spec("yaml"), "compare-routing needs PyYAML")
    def test_default_routing_commands_point_grafana_users_to_the_importer(self):
        config = ROOT / "demo/payment-routing-audit.yml"
        command_hint = b"incident-to-promtool prepare-routing-capture INPUT.json --input-format grafana-webhook"
        for args in [("prepare-routing-capture", self.source),
                     ("check-routing", self.source, "--config", config, "--expect-receiver", "payments-oncall"),
                     ("compare-routing", self.source, "--before", config, "--after", config)]:
            with self.subTest(command=args[0]):
                result = self.cli(*args, status=2)
                self.assertIn(command_hint, result.stderr)
                self.assertEqual(result.stdout, b"")
        for other in [{"version": "1", "alerts": []}, {"version": "1", "truncatedAlerts": 0, "alerts": {}},
                      {**self.payload, "version": "3"}]:
            with self.subTest(other=other):
                generic = self.cli("prepare-routing-capture", "-", stdin=json.dumps(other).encode(), status=2)
                self.assertNotIn(command_hint, generic.stderr)
                self.assertIn(b"expected an Alertmanager webhook object", generic.stderr)

    def test_rejects_incomplete_or_differently_shaped_payloads_without_output(self):
        bad = [[], {"state": "alerting", "text": "custom"}, {**self.payload, "version": 1},
               {**self.payload, "version": "4"}, {k: v for k, v in self.payload.items() if k != "truncatedAlerts"},
               *({**self.payload, "truncatedAlerts": x} for x in (1, -1, False, "0", 0.0, None)),
               {**self.payload, "alerts": []}, {**self.payload, "alerts": [{"labels": {"team": True}}]}]
        for payload in bad:
            with self.subTest(payload=payload):
                error = self.cli("prepare-routing-capture", "-", *GRAFANA, "--output", self.output,
                                 status=2, stdin=json.dumps(payload).encode(), no_site=True)
                self.assertEqual(error.stdout, b"")
                self.assertFalse(self.output.exists())
        error = self.cli("prepare-routing-capture", self.source, *GRAFANA, "--verify-api-receivers", "routes.yml",
                         status=2, no_site=True)
        self.assertIn(b"--verify-api-receivers requires --input-format alertmanager-api", error.stderr)

    @unittest.skipUnless(AMTOOL and importlib.util.find_spec("yaml"), "needs amtool and PyYAML")
    def test_checked_projection_replays_a_lost_page_and_keeps_the_warning(self):
        before = ROOT / "demo/payment-routing-audit.yml"
        after = ROOT / "demo/payment-routing-stop.yml"
        prepare = ("prepare-routing-capture", self.source, *GRAFANA, "--amtool", AMTOOL,
                   "--verify-config", before, "--verify-config", after, "--output", self.output)
        rejected = self.cli(*prepare, "--keep-label", "alertname", status=1)
        self.assertIn(b"alert 1", rejected.stderr)
        self.assertFalse(self.output.exists())
        self.cli(*prepare, "--keep-label", "alertname", "--keep-label", "severity", "--verify-match-counts")
        self.assertEqual([a["labels"] for a in json.loads(self.output.read_bytes())["alerts"]],
                         [{k: v for k, v in labels.items() if k != "team"} for labels in self.labels])
        result = self.cli("compare-routing", self.output, "--before", before, "--after", after, "--amtool", AMTOOL,
                          "--fail-on", "protected-removal", "--protect-receiver", "payments-oncall", "--format", "json",
                          status=1)
        page, warning = json.loads(result.stdout)["webhooks"][0]["alerts"]
        self.assertEqual(page["removed_protected_receivers"], ["payments-oncall"])
        self.assertFalse(page["passed"])
        self.assertTrue(warning["passed"])


if __name__ == "__main__":
    unittest.main()
