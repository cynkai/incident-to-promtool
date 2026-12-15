import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demo" / "record"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))


class RedactBundleTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)
        self.original = self.work / "private recording.zip"
        self.shared = self.work / "shared.zip"

    def cli(self, *args, cwd=None, status=0):
        result = subprocess.run(
            [sys.executable, "-E", "-S", ROOT / "incident_to_promtool.py", *args],
            cwd=cwd or self.work, capture_output=True, timeout=30, env=dict(os.environ, PATH=""),
        )
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        self.assertNotIn(b"worker-", result.stdout + result.stderr)
        return result.stdout

    def test_label_inventory_works_without_promtool_and_omits_values(self):
        self.cli("bundle", ROOT / "demo/churn/demo.json", "--matrix", DEMO / "incident.matrix.json",
                 "--rule-file", DEMO / "before.rules.yml", "--output", self.original)
        args = ("redact-bundle", self.original, "--list-labels")
        plain = self.cli(*args)
        self.assertIn(b"pod", plain)
        self.assertIn(b"service", plain)
        machine = self.cli(*args, "--format", "json")
        self.assertNotIn(b"checkout", plain + machine)
        report = json.loads(machine)
        self.assertEqual(report["schema_version"], 1)
        self.assertEqual(report["labels"], [
            {"name": "pod", "input_series": 3, "expected_alerts": 2, "external": False, "distinct_values": 3},
            {"name": "service", "input_series": 3, "expected_alerts": 2, "external": False, "distinct_values": 1},
        ])
        self.assertEqual(report["rule_files"], 1)
        self.assertEqual(report["annotations"], 0)
        self.assertFalse(report["external_url"])
        self.assertEqual(list(self.work.iterdir()), [self.original])

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_relocated_bundle_regenerates_and_still_catches_both_wrong_workers(self):
        self.cli("record", "--matrix", DEMO / "incident.matrix.json", "--rule-file", DEMO / "before.rules.yml",
                 "--alertname", "QueueBacklog", "--promtool", PROMTOOL, "--bundle", self.original)
        original = self.original.read_bytes()
        args = ("redact-bundle", self.original, "--label", "pod", "--promtool", PROMTOOL)
        receipt = json.loads(self.cli(*args, "--output", self.shared, "--format", "json"))
        self.assertEqual(receipt["labels"], [
            {"name": "pod", "input_series": 3, "expected_alerts": 4, "external": False, "distinct_values": 3},
        ])
        self.assertEqual(receipt["replacements"], 3)
        self.assertEqual(receipt["sha256"], hashlib.sha256(self.shared.read_bytes()).hexdigest())
        self.assertTrue(receipt["replay"]["passed"])
        self.assertEqual((receipt["replay"]["matched"], receipt["replay"]["total"]), (6, 6))
        recipient = self.work / "offline recipient"
        recipient.mkdir()
        second = recipient / "renamed.zip"
        self.cli(*args, "--output", second, cwd=recipient)
        self.assertEqual(second.read_bytes(), self.shared.read_bytes())
        self.assertEqual(self.original.read_bytes(), original)
        self.original.unlink()
        self.shared.unlink()

        self.cli("verify-bundle", second, "--replay", "--require-metric", "queue", "--max-gap", "1m",
                 "--promtool", PROMTOOL, cwd=recipient)
        self.cli("compare-bundle", second, "--after", DEMO / "after.rules.yml", "--promtool", PROMTOOL,
                 "--json-report", "review.json", "--junit-report", "review.xml", cwd=recipient, status=1)
        raw = (recipient / "review.json").read_bytes()
        self.assertNotIn(b"worker-", raw + (recipient / "review.xml").read_bytes())
        comparison = json.loads(raw)
        self.assertEqual(comparison["summary"]["before"], {"matched": 6, "total": 6})
        self.assertEqual(comparison["summary"]["after"], {"matched": 4, "total": 6})
        self.assertEqual([row["offset_ms"] for row in comparison["fixtures"][0]["changes"]], [120000, 180000])

        with ZipFile(second) as archive:
            for name in archive.namelist():
                self.assertNotIn(b"worker-", archive.read(name), name)
            self.assertEqual(archive.read("rules/rules-1.yml"), (DEMO / "before.rules.yml").read_bytes())
            capture = json.loads(archive.read("capture.json"))
            self.assertEqual(capture["redaction"]["labels"], ["pod"])
            self.assertEqual(capture["redaction"]["replacements"], 3)
            self.assertEqual(capture["recording"]["evaluation_ticks"], 6)
            matrix = json.loads(archive.read("incident.matrix.json"))["data"]["result"]
            self.assertEqual(len({row["metric"]["pod"] for row in matrix}), 3)
            self.assertEqual({row["metric"]["service"] for row in matrix}, {"checkout"})
            archive.extractall(recipient)

        self.cli("incident.json", "--matrix", "incident.matrix.json", "--output", "regenerated.test.yml",
                 *capture["generation_options"], cwd=recipient)
        expected = (recipient / "incident.test.yml").read_bytes()
        self.assertEqual((recipient / "regenerated.test.yml").read_bytes(), expected)

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_equal_values_across_selected_labels_get_one_alias_and_keep_raw_sample_times(self):
        matrix = json.loads((DEMO / "incident.matrix.json").read_bytes())
        series = matrix["data"]["result"]
        for row in series:
            row["metric"]["instance"] = row["metric"]["pod"]
            # A retained label already uses the first generated alias.
            row["metric"]["tenant"] = "masked-0001"
        series[0]["values"][1][0] = 1735689659.999
        (self.work / "raw.json").write_text(json.dumps(matrix), encoding="utf-8")
        self.cli("record", DEMO / "record.json", "--matrix", "raw.json", "--alertname", "QueueBacklog",
                 "--round-up", "--max-gap", "61s", "--require-metric", "queue",
                 "--promtool", PROMTOOL, "--bundle", self.original)
        receipt = json.loads(self.cli("redact-bundle", self.original, "--label", "pod", "--label", "instance",
                                      "--output", self.shared, "--promtool", PROMTOOL, "--format", "json"))
        self.assertEqual(receipt["replacements"], 3)
        with ZipFile(self.shared) as archive:
            rows = json.loads(archive.read("incident.matrix.json"))["data"]["result"]
            self.assertCountEqual([row["values"] for row in rows], [row["values"] for row in series])
            for row in rows:
                self.assertEqual(row["metric"]["instance"], row["metric"]["pod"])
                self.assertEqual(row["metric"]["tenant"], "masked-0001")
                self.assertNotEqual(row["metric"]["pod"], row["metric"]["tenant"])
            capture = json.loads(archive.read("capture.json"))
            self.assertEqual(capture["shifted_sample_count"], 1)
            self.assertEqual(capture["generation_options"],
                             ["--round-up", "--max-gap", "61s", "--require-metric", "queue"])
            config = json.loads(archive.read("incident.json"))
            active = next(row["metric"] for row in rows if row["values"] == series[0]["values"])
            firing = [alert["labels"] for check in config["expectations"] for alert in check["alerts"]]
            self.assertEqual([labels["pod"] for labels in firing], [active["pod"]] * 4)
            self.assertEqual([labels["instance"] for labels in firing], [active["instance"]] * 4)
