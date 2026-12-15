import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile


CLI = Path(__file__).resolve().parents[1] / "incident_to_promtool.py"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))
POD = '서버."카드"\\입금'
REGION = "서울[1].*(동부)$"
URL = "https://ops.invalid"
RULE = """groups:
- name: paging
  rules:
  - alert: Pressure
    expr: depth > 5
    labels:
      region: '{{ $externalLabels.region }}'
    annotations:
      note: 'check {{ $labels.pod }} / {{ $externalLabels.region }} ({{ $labels.pod }})'
      link: '{{ $externalURL }}/queue'
"""


class RedactContextTests(unittest.TestCase):
    def cli(self, *args):
        result = subprocess.run([sys.executable, "-E", "-S", CLI, *args], cwd=self.root,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        # One value is a prefix of the other. Rendered text needs the longest literal match.
        pods = [POD, POD + "+1"]
        alerts = [{
            "labels": {"pod": pod, "region": REGION},
            "annotations": {"note": f"check {pod} / {REGION} ({pod})", "link": URL + "/queue"},
        } for pod in pods]
        config = {
            "start": "2025-01-01T00:00:00Z", "end": "2025-01-01T00:02:00Z",
            "sample_interval": "1m", "evaluation_interval": "1m", "allow_nonfinite_samples": True,
            "rule_files": ["rules.yml"], "group_eval_order": ["paging"],
            "external_labels": {"region": REGION, "team": "payments"}, "external_url": URL,
            "expectations": [{"at": at, "alertname": "Pressure", "alerts": expected}
                             for at, expected in (("0s", []), ("1m", alerts), ("2m", []))],
        }
        series = [{
            "metric": {"__name__": "depth", "pod": pod},
            "values": [[1735689600, "NaN"], [1735689659.999, "7"], [1735689720, "0"]],
        } for pod in pods]
        matrix = {"status": "success", "data": {"resultType": "matrix", "result": series}}
        (self.root / "config.json").write_text(json.dumps(config), encoding="utf-8")
        (self.root / "matrix.json").write_text(json.dumps(matrix), encoding="utf-8")
        (self.root / "rules.yml").write_text(RULE, encoding="utf-8")
        self.cli("bundle", "config.json", "--matrix", "matrix.json", "--output", "source.zip",
                 "--round-up", "--max-gap", "61s", "--require-metric", "depth")

    def test_inventory_counts_external_and_rendered_fields_without_showing_values(self):
        output = self.cli("redact-bundle", "source.zip", "--list-labels", "--format", "json")
        report = json.loads(output)
        for value in ("서버", "서울", "payments", URL, "check "):
            self.assertNotIn(value, json.dumps(report, ensure_ascii=False))
        self.assertTrue(report["external_url"])
        self.assertEqual(report["annotations"], 4)
        self.assertEqual(report["labels"], [
            {"name": "pod", "input_series": 2, "expected_alerts": 2, "external": False, "distinct_values": 2},
            {"name": "region", "input_series": 0, "expected_alerts": 2, "external": True, "distinct_values": 1},
            {"name": "team", "input_series": 0, "expected_alerts": 0, "external": True, "distinct_values": 1},
        ])

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_masked_templates_replay_with_the_original_sampling_and_coverage_settings(self):
        self.cli("redact-bundle", "source.zip", "--label", "pod", "--label", "region",
                 "--output", "shared.zip", "--promtool", PROMTOOL)
        with ZipFile(self.root / "source.zip") as source, ZipFile(self.root / "shared.zip") as shared:
            for name in shared.namelist():
                for secret in ("서버", "서울"):
                    self.assertNotIn(secret.encode(), shared.read(name))
            self.assertEqual(shared.read("rules/rules-1.yml"), RULE.encode())
            config = json.loads(shared.read("incident.json"))
            summary = json.loads(shared.read("capture.json"))
            original = json.loads(source.read("capture.json"))
            for key in ("start", "end", "shifted_sample_count", "max_shift_ms", "nonfinite_samples",
                        "generation_options", "coverage_gate", "required_metrics", "checkpoint_count"):
                self.assertEqual(summary[key], original[key])
            self.assertNotIn("recording", summary)
            self.assertEqual(config["group_eval_order"], ["paging"])
            self.assertEqual(config["external_url"], URL)
            self.assertEqual(config["external_labels"]["team"], "payments")
            region = config["external_labels"]["region"]
            self.assertNotEqual(region, REGION)
            matrix = json.loads(shared.read("incident.matrix.json"))["data"]["result"]
            pods = {row["metric"]["pod"] for row in matrix}
            self.assertEqual(len(pods | {region}), 3)
            alerts = config["expectations"][1]["alerts"]
            self.assertCountEqual(alerts, [{
                "labels": {"pod": pod, "region": region},
                "annotations": {"note": f"check {pod} / {region} ({pod})", "link": URL + "/queue"},
            } for pod in pods])
            coverage = json.loads(shared.read("coverage.json"))
            shared.extractall(self.root)
        verified = json.loads(self.cli("verify-bundle", "shared.zip", "--replay", "--promtool", PROMTOOL,
                                       "--max-gap", "61s", "--require-metric", "depth", "--format", "json"))
        self.assertEqual(verified["coverage"], coverage)
        self.assertEqual(verified["replay"]["matched"], 3)
        self.cli("incident.json", "--matrix", "incident.matrix.json", "--output", "rebuilt.test.yml",
                 *summary["generation_options"])
        self.assertEqual((self.root / "rebuilt.test.yml").read_bytes(), (self.root / "incident.test.yml").read_bytes())
