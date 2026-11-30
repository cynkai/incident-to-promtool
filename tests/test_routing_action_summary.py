from contextlib import redirect_stdout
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
