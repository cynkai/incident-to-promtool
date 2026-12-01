from contextlib import redirect_stdout
from html import unescape
import importlib.util
from io import StringIO
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from alertmanager_routing import comparison_markdown


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("routing_summary", ROOT / "compare-routing" / "routing_summary.py")
summary = importlib.util.module_from_spec(spec)
with patch.object(sys, "path", [str(ROOT / "scripts"), *sys.path]):
    spec.loader.exec_module(summary)


def row(index, removed=(), added=()):
    return {"index": index, "labels": {"alertname": "QueueHigh"}, "before_receivers": ["audit", *removed],
            "after_receivers": ["audit", *added], "added_receivers": added, "removed_receivers": removed,
            "changed": bool(added or removed), "passed": not removed}


def report(alerts):
    losses = sum(bool(alert["removed_receivers"]) for alert in alerts)
    return {"passed": not losses, "fail_on": "removal",
            "before": {"path": "before.yml", "sha256": "1" * 64}, "after": {"path": "after.yml", "sha256": "2" * 64},
            "summary": {"alerts": len(alerts), "changed": sum(a["changed"] for a in alerts), "removed_from": losses},
            "webhooks": [{"path": "payments|<prod>.json", "sha256": "3" * 64, "alerts": alerts}]}


class RoutingActionSummaryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "summary"

    def publish(self, data, size):
        with patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(self.path)}), redirect_stdout(StringIO()) as log:
            summary.publish_summary(data, report_bytes=size)
        return log.getvalue()

    def test_small_action_summary_matches_the_cli(self):
        data = report([row(1, removed=["oncall"])])
        self.assertIn("Failed", self.publish(data, 600))
        self.assertEqual(self.path.read_text(), comparison_markdown(data) + "\n")

    def test_compact_summary_identifies_revisions_of_the_same_capture(self):
        data = report([row(1, removed=["pager"]), row(1, added=["audit"])])
        source = data["webhooks"][0]
        base, head = "a" * 40, "b" * 40
        data["webhook_directory"] = {"path": ".", "files": 2, "commit": base, "include_commit": head, "included_files": 1}
        data["webhooks"] = [dict(source, commit=commit, alerts=[alert])
                            for commit, alert in zip((base, head), source["alerts"])]
        self.publish(data, summary.SUMMARY_BYTES + 1)
        lines = [line for line in self.path.read_text().splitlines() if line.startswith("- ")]
        self.assertEqual(len(lines), 2)
        self.assertIn(base[:12], lines[0])
        self.assertIn(head[:12], lines[1])

    def test_compact_summary_prioritizes_lost_receivers_and_preserves_all_input_rows(self):
        alerts = [row(1)] + [row(n, added=["audit copy"]) for n in range(2, 32)]
        removed = ["당직|<주>", "ops", "team", "users"]
        alerts.append(row(32, removed=removed))
        alerts[-1]["labels"]["description"] = "💶" * 250_000
        data = report(alerts)
        data["webhooks"][0]["path"] += "\udcff"
        with patch.object(summary, "comparison_markdown", side_effect=AssertionError("oversized report")):
            self.publish(data, 1_000_000)
        text = self.path.read_text()
        self.assertIn("Failed under the removal gate", text)
        self.assertLess(text.index("alert 32."), text.index("alert 2."))
        self.assertNotIn("alert 1.", text)
        self.assertIn("payments&#124;&#60;prod&#62;.json", text)
        self.assertIn("&#92;udcff", text)
        self.assertIn("당직&#124;&#60;주&#62;", text)
        self.assertIn("(+1 more)", text)
        self.assertIn("12 alerts omitted. See `report-path`", text)
        self.assertEqual(data["webhooks"][0]["alerts"][-1]["removed_receivers"], removed)
        self.assertEqual(len(data["webhooks"][0]["alerts"]), 32)

    def test_compact_summary_shows_integration_reduction_even_when_receiver_set_is_unchanged(self):
        alerts = [row(index, added=["audit"]) for index in range(1, 26)]
        alerts.extend([row(26, removed=["oncall"]), row(27)])
        reductions = [{"receiver": "queue|<oncall>", "integration": key, "before": 2, "after": 1}
                      for key in ("slack_configs", "webhook_configs")]
        data = report(alerts)
        for alert in alerts:
            alert["integration_reductions"] = []
        alerts[-1].update(passed=False, integration_reductions=reductions)
        data["fail_on"] = "integration-removal"
        data["summary"].update(integration_failures=2, integration_reductions=1)
        for available in (68, 2048, summary.SUMMARY_BYTES):
            with self.subTest(available=available):
                previous = b"x" * (summary.SUMMARY_BYTES - available)
                self.path.write_bytes(previous)
                log = self.publish(data, summary.SUMMARY_BYTES + 1)
                self.assertIn("1 saw fewer integrations on retained receivers", log)
                self.assertIn("2 failed the gate", log)
                document = self.path.read_bytes()
                self.assertTrue(document.startswith(previous))
                self.assertLessEqual(len(document), summary.SUMMARY_BYTES)
                text = document[len(previous):].decode()
                if available == 68:
                    self.assertIn("2/27 failed, 1 with fewer integrations", text)
                    continue
                lines = [line for line in text.splitlines() if line.startswith("- ")]
                self.assertLessEqual(len(lines), 20)
                self.assertIn("**Fail**", lines[0])
                self.assertIn("alert 27.", lines[0])
                self.assertIn("queue&#124;&#60;oncall&#62;", lines[0])
                self.assertIn("slack_configs", unescape(lines[0]))
                self.assertIn("2 → 1", lines[0])
                self.assertIn("(+1 more)", lines[0])
                self.assertIn("alert 26.", lines[1])
                self.assertIn("**Pass**", lines[2])

    def test_existing_summary_consumes_the_byte_budget(self):
        data = report([row(1, removed=["당직" * 300]), row(2)])
        for available in (0, 1, 38, 65, 192, 512, 2048):
            with self.subTest(available=available):
                previous = b"x" * (summary.SUMMARY_BYTES - available)
                self.path.write_bytes(previous)
                log = self.publish(data, 2049)
                document = self.path.read_bytes()
                self.assertIn("Failed", log)
                self.assertTrue(document.startswith(previous))
                self.assertLessEqual(len(document), summary.SUMMARY_BYTES)
                appended = document[len(previous):].decode()
                if available < 2:
                    self.assertEqual(appended, "")
                else:
                    self.assertIn("Failed", appended)
                if available >= 65:
                    self.assertIn("report-path", appended)
                if "- **Fail**" in appended:
                    self.assertIn("Added —.", appended)

        one = report([row(1, removed=["oncall"])])
        size = len(summary.compact_summary(one, "Failed", 2048))
        for budget in (size - 1, size):
            with self.subTest(single_alert_budget=budget):
                self.assertLessEqual(len(summary.compact_summary(one, "Failed", budget)), budget)

    def test_compact_duplicate_match_summary_puts_increases_ahead_of_cleanup_and_budgets_them(self):
        receiver = "audit|<복구>"
        cleanup, stable, worse = row(1), row(2), row(3)
        for alert, old, new in ((cleanup, 2, 1), (stable, 2, 2), (worse, 2, 3)):
            alert.update(before_receivers=[receiver], after_receivers=[receiver],
                         before_match_counts={receiver: old}, after_match_counts={receiver: new},
                         duplicate_match_increases=[], passed=True)
        worse.update(duplicate_match_increases=[{"receiver": receiver, "before": 2, "after": 3}], passed=False)
        data = report([cleanup, stable, worse])
        data.update(fail_on="duplicate-match-increase", passed=False)
        data["summary"]["duplicate_match_increases"] = 1
        for budget in (32, 2048):
            self.path.write_bytes(b"x" * (summary.SUMMARY_BYTES - budget))
            log = self.publish(data, summary.SUMMARY_BYTES + 1)
            self.assertIn("1 had increased duplicate route matches", log)
            document = self.path.read_bytes()
            self.assertLessEqual(len(document), summary.SUMMARY_BYTES)
            text = unescape(document[summary.SUMMARY_BYTES - budget:].decode())
            if budget == 32:
                self.assertIn("1/3 failed", text)
                continue
            self.assertIn(f'"{receiver}" 2 → 3', text)
            self.assertIn(f'"{receiver}" 2 → 1', text)
            self.assertLess(text.index("**Fail**"), text.index("**Pass**"))
            self.assertNotIn("alert 2.", text)
            self.assertIn("1 alert omitted", text)

    def test_compact_combined_summary_keeps_each_failed_gate_and_different_kinds_of_evidence(self):
        gates = ["integration-removal", "duplicate-match-increase", "protected-removal", "any-change"]
        cleanup, reduction, overlap = row(1), row(2), row(3)
        loss, addition = row(4, removed=["pager"]), row(5, added=["chat"])
        alerts = [cleanup, reduction, overlap, loss, addition]
        for alert in alerts:
            alert.update(before_match_counts=dict.fromkeys(alert["before_receivers"], 1),
                         after_match_counts=dict.fromkeys(alert["after_receivers"], 1),
                         removed_protected_receivers=[], duplicate_match_increases=[], integration_reductions=[],
                         failed_gates=[], passed=alert is cleanup)
        cleanup["before_match_counts"]["audit"] = 2
        delta = {"receiver": "audit", "integration": "webhook_configs", "before": 1, "after": 0}
        reduction.update(failed_gates=gates[:1], integration_reductions=[delta])
        overlap["after_match_counts"]["audit"] = 2
        overlap.update(failed_gates=gates[:2], integration_reductions=[delta],
                       duplicate_match_increases=[{"receiver": "audit", "before": 1, "after": 2}])
        loss.update(failed_gates=[gates[0], *gates[2:]], removed_protected_receivers=["pager"])
        addition.update(failed_gates=gates[-1:])
        data = report(alerts)
        data.update(fail_on=gates, protected_receivers=["pager"])
        data["summary"].update(failed_alerts=4, integration_reductions=2, integration_failures=3,
                               duplicate_match_increases=1, protected_losses=1)

        log = self.publish(data, summary.SUMMARY_BYTES + 1)
        self.assertIn("4/5 alerts failed at least one gate", log)
        for gate, failures in zip(gates, (3, 1, 1, 2)):
            self.assertIn(f"{gate} ({failures})", log)
        lines = [unescape(line) for line in self.path.read_text().splitlines() if line.startswith("- ")]
        self.assertEqual(len(lines), 5)
        for line, alert in zip(lines, [reduction, overlap, loss, addition, cleanup]):
            self.assertIn(f"alert {alert['index']}.", line)
            for gate in alert["failed_gates"]:
                self.assertIn(gate, line)
        self.assertIn("webhook_configs", lines[0])
        self.assertNotIn("route matches", lines[0])
        self.assertIn("webhook_configs", lines[1])
        self.assertIn('"audit" 1 → 2', lines[1])
        self.assertIn("pager", lines[2])
        self.assertIn("chat", lines[3])
        self.assertIn('"audit" 2 → 1', lines[4])

        self.path.write_bytes(b"x" * (summary.SUMMARY_BYTES - 32))
        self.publish(data, summary.SUMMARY_BYTES + 1)
        text = self.path.read_bytes()
        self.assertLessEqual(len(text), summary.SUMMARY_BYTES)
        self.assertIn(b"4/5 failed", text[-32:])

        # The repeated integration failure must leave room for the other failing gates.
        alerts.insert(2, dict(reduction, index=6))
        data["summary"].update(alerts=6, failed_alerts=5, integration_reductions=3, integration_failures=4)
        self.path.write_bytes(b"")
        with patch.object(summary, "MAX_EXAMPLES", 3):
            self.publish(data, summary.SUMMARY_BYTES + 1)
        preview = self.path.read_text()
        self.assertNotIn("alert 6.", preview)
        for example in (reduction, overlap, loss):
            self.assertIn(f"alert {example['index']}.", preview)

    def test_compact_summary_prioritizes_replaced_webhook_targets_even_when_totals_match(self):
        gate = "webhook-target-removal"
        alerts = [row(index, removed=["retired"]) for index in range(1, 26)]
        receiver = 'pager|<primary>'
        losses = [{"receiver": receiver, "before": 2, "after": 2, "removed": 1}]
        for alert in alerts:
            alert.update(passed=True, webhook_target_losses=[])
        alerts.append(dict(row(26), before_receivers=[receiver], after_receivers=[receiver],
                           passed=False, webhook_target_losses=losses))
        data = report(alerts)
        data.update(fail_on=gate, passed=False)
        data["summary"]["webhook_target_failures"] = 1

        for budget in (32, 2048):
            self.path.write_bytes(b"x" * (summary.SUMMARY_BYTES - budget))
            log = self.publish(data, summary.SUMMARY_BYTES + 1)
            self.assertIn("1 lost at least one baseline webhook target", log)
            document = self.path.read_bytes()
            self.assertLessEqual(len(document), summary.SUMMARY_BYTES)
            preview = document[summary.SUMMARY_BYTES - budget:].decode()
            if budget == 32:
                self.assertIn("1/26 failed", preview)
                continue
            first, *rest = [line for line in preview.splitlines() if line.startswith("- ")]
            self.assertIn("alert 26.", first)
            self.assertIn("pager&#124;&#60;primary&#62;", first)
            self.assertIn("lost 1 baseline webhook target (2 before, 2 after)", unescape(first))
            self.assertIn("**Pass**", rest[0])

        # One example per failing gate, even when many earlier alerts lost a receiver.
        data["fail_on"] = ["removal", gate]
        data["summary"]["failed_alerts"] = len(alerts)
        for alert in alerts:
            alert.update(failed_gates=["removal"] if alert["removed_receivers"] else [gate], passed=False)
        self.path.write_bytes(b"")
        with patch.object(summary, "MAX_EXAMPLES", 2):
            self.publish(data, summary.SUMMARY_BYTES + 1)
        first, second = [line for line in self.path.read_text().splitlines() if line.startswith("- ")]
        self.assertIn("alert 1. Failed removal", first)
        self.assertIn("alert 26. Failed webhook-target-removal", second)
        self.assertIn("lost 1 baseline webhook target", second)

    def test_compact_summary_highlights_resolved_notification_loss_and_preserves_tiny_budget(self):
        gate = "resolved-webhook-loss"
        allowed = row(1, removed=["retired"])
        allowed.update(passed=True, resolved_webhook_losses=[])
        loss = row(2)
        loss.update(passed=False, resolved_webhook_losses=[{"receiver": "audit", "before": 2, "after": 2, "removed": 1}])
        data = report([allowed, loss])
        data.update(fail_on=gate, passed=False)
        data["summary"]["resolved_webhook_failures"] = 1
        log = self.publish(data, summary.SUMMARY_BYTES + 1)
        self.assertIn("1 lost at least one webhook target for resolved notifications", log)
        lines = [unescape(line) for line in self.path.read_text().splitlines() if line.startswith("- ")]
        self.assertIn("alert 2.", lines[0])
        self.assertIn("resolved notifications", lines[0])
        self.assertIn("2 enabled before, 2 enabled after", lines[0])
        self.assertIn("alert 1.", lines[1])

        prefix = b"x" * (summary.SUMMARY_BYTES - 32)
        self.path.write_bytes(prefix)
        self.publish(data, summary.SUMMARY_BYTES + 1)
        document = self.path.read_bytes()
        self.assertTrue(document.startswith(prefix))
        self.assertLessEqual(len(document), summary.SUMMARY_BYTES)
        self.assertIn(b"1/2 failed", document[len(prefix):])

    def test_compact_summary_puts_late_protected_losses_before_allowed_removals(self):
        oncall = "zz-당직"
        alerts = [row(n, removed=["retired chat"]) for n in range(1, 26)]
        alerts.append(row(26, removed=["a", "b", "c", oncall]))
        data = report(alerts)
        data.update(fail_on="protected-removal", protected_receivers=[oncall])
        data["summary"]["protected_losses"] = 1
        for alert in alerts:
            protected = [oncall] if oncall in alert["removed_receivers"] else []
            alert.update(removed_protected_receivers=protected, passed=not protected)

        for available in (2048, summary.SUMMARY_BYTES):
            with self.subTest(available=available):
                previous = b"x" * (summary.SUMMARY_BYTES - available)
                self.path.write_bytes(previous)
                self.publish(data, summary.SUMMARY_BYTES + 1)
                document = self.path.read_bytes()
                self.assertTrue(document.startswith(previous))
                self.assertLessEqual(len(document), summary.SUMMARY_BYTES)
                text = document[len(previous):].decode()
                self.assertIn("1 lost at least one protected receiver", text)
                lines = [line for line in text.splitlines() if line.startswith("- ")]
                self.assertIn(f"{len(alerts) - len(lines)} alerts omitted", text)
                self.assertLessEqual(len(lines), 20)
                self.assertIn("**Fail**", lines[0])
                self.assertIn("alert 26.", lines[0])
                self.assertIn(oncall, lines[0])
                self.assertIn("alert 1.", lines[1])
                self.assertIn("**Pass**", lines[1])

    def test_tight_budget_shows_protected_failure_or_its_count_before_allowed_changes(self):
        failing = row(2, removed=["pager"])
        failing["removed_protected_receivers"] = ["pager"]
        allowed = row(1, added=["chat"])
        allowed["removed_protected_receivers"] = []
        data = report([allowed, failing])
        data.update(fail_on="protected-removal", protected_receivers=["pager"])
        data["summary"]["protected_losses"] = 1
        source = data["webhooks"][0]
        data["webhooks"] = [dict(source, path="ok.json", alerts=[allowed]),
                            dict(source, path="<" * 200 + ".json", alerts=[failing])]

        for available in (32, 64, 430, 650):
            with self.subTest(available=available):
                previous = b"x" * (summary.SUMMARY_BYTES - available)
                self.path.write_bytes(previous)
                self.publish(data, summary.SUMMARY_BYTES + 1)
                document = self.path.read_bytes()
                self.assertTrue(document.startswith(previous))
                self.assertLessEqual(len(document), summary.SUMMARY_BYTES)
                text = document[len(previous):].decode()
                self.assertIn("Failed", text)
                if available == 32:
                    self.assertIn("1 protected loss.", text)
                if available == 64:
                    self.assertIn("1 alert lost a protected receiver", text)
                if available == 650:
                    self.assertIn("**Fail**", text)
                    self.assertIn("alert 2.", text)
                    self.assertIn("pager", text)
                    self.assertIn("…", text)
                else:
                    self.assertNotIn("- **Pass**", text)
                    self.assertNotIn("ok.json", text)
