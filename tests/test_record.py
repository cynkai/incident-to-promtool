import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from alert_recording import recording_offsets


ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demo" / "churn"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))


class RecordingWindowTests(unittest.TestCase):
    def test_budget_counts_zero_and_every_selected_name_and_ignores_incomplete_ticks(self):
        config = {"start": "2025-01-01T00:00:00Z", "end": "2025-01-01T00:00:09.999Z",
                  "evaluation_interval": "2ms"}
        offsets = recording_offsets(config, ["A", "B"])
        self.assertEqual((len(offsets), offsets[0], offsets[-1]), (5000, 0, 9998))
        config["end"] = "2025-01-01T00:00:10Z"
        with self.assertRaisesRegex(ValueError, "10,000"):
            recording_offsets(config, ["A", "B"])


@unittest.skipUnless(PROMTOOL, "needs promtool")
class RecordingTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = json.loads((DEMO / "demo.json").read_bytes())
        self.rules = self.root / "baseline.yml"
        self.rules.write_bytes((DEMO / "before.rules.yml").read_bytes())
        self.output = self.root / "saved.yml"

    def record(self, *options, status=0):
        (self.root / "config.json").write_text(json.dumps(self.config), encoding="utf-8")
        result = subprocess.run([
            sys.executable, ROOT / "incident_to_promtool.py", "record", "config.json",
            "--matrix", DEMO / "incident.matrix.json", "--rule-file", self.rules,
            "--alertname", "QueueBacklog", "--promtool", PROMTOOL,
            "--output", self.output, "--summary-format", "json", *options,
        ], cwd=self.root, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, status, result.stderr + result.stdout)
        if status:
            self.assertEqual(result.stdout, "")
            self.assertNotIn("Traceback", result.stderr)
            self.assertEqual(set(self.root.iterdir()), {self.root / "config.json", self.rules})
            return result.stderr
        return json.loads(result.stdout)

    def test_merges_supplied_expectations_and_keeps_unselected_checks_and_provenance(self):
        self.config["expectations"].append({"at": "60s", "alertname": "Secondary", "alerts": []})
        self.config["end"] = "2025-01-01T00:05:31Z"
        self.config["sample_interval"] = "auto"
        with self.rules.open("a", encoding="utf-8") as file:
            file.write("      - alert: Secondary\n        expr: queue > 500\n")
        summary = self.record("--require-metric", "queue")
        self.assertEqual(summary["fixture_sha256"], hashlib.sha256(self.output.read_bytes()).hexdigest())
        self.assertEqual(summary["checkpoint_count"], 7)
        self.assertEqual(summary["sampling_mode"], "auto_exact")
        self.assertEqual(summary["recording"], {
            "evaluation_ticks": 6, "last_offset_ms": 300_000, "supplied_checkpoints": 5, "added_checkpoints": 2,
            "rule_files": [{"path": "baseline.yml", "sha256": hashlib.sha256(self.rules.read_bytes()).hexdigest()}],
            "alerts": [{"alertname": "QueueBacklog", "firing_checkpoints": 4,
                        "first_firing_offset_ms": 60_000, "last_firing_offset_ms": 240_000}],
        })
        checks = json.loads(self.output.read_bytes())["tests"][0]["alert_rule_test"]
        self.assertEqual(checks[2], {"eval_time": "60s", "alertname": "Secondary", "exp_alerts": []})
        self.assertEqual([case["eval_time"] for case in checks], ["0s", "60s", "60s", "120s", "180s", "240s", "300s"])
        self.assertNotIn("worker-1", json.dumps(summary))

    def test_disagreement_with_supplied_expectations_aborts_without_publishing_or_dumping_values(self):
        for name in ("QueueBacklog", "Secondary"):
            with self.subTest(name=name):
                self.config["expectations"] = [{"at": "1m", "alertname": name,
                                                "alerts": [{"labels": {"pod": "private"}}]}]
                error = self.record(status=1)
                self.assertIn("supplied expectation", error)
                self.assertIn(name, error)
                self.assertIn("60s", error)
                self.assertNotIn("private", error)
                self.assertNotIn("worker-1", error)

    def test_capture_gates_still_apply_and_template_execution_errors_are_not_recorded(self):
        self.config["expectations"] = []
        self.assertIn("missing_metric", self.record("--require-metric", "missing_metric", status=1))
        with self.rules.open("a", encoding="utf-8") as file:
            file.write("        annotations:\n          note: '{{ query \"missing\" | first | value }}'\n")
        self.assertIn("error expanding template", self.record(status=1))

    def test_conflicting_alertname_cannot_be_silently_replaced_by_promtool(self):
        labels = self.config["expectations"][1]["alerts"][0]["labels"]
        labels["alertname"] = "OtherQueue"
        self.assertIn("alertname label conflicts", self.record(status=1))
        labels["alertname"] = "QueueBacklog"
        self.assertEqual(self.record()["checkpoint_count"], 6)

    def test_unparseable_unselected_name_does_not_dump_supplied_labels(self):
        self.config["expectations"] = [{"at": "1m", "alertname": "Other\n",
                                        "alerts": [{"labels": {"pod": "private"}}]}]
        error = self.record(status=1)
        self.assertIn("single-line", error)
        self.assertNotIn("private", error)

    def test_early_and_subsecond_firings_keep_the_exact_rendered_annotation(self):
        del self.config["expectations"]
        self.config.update(end="2025-01-01T00:00:00.550Z", evaluation_interval="250ms", sample_interval="auto")
        self.rules.write_text("""groups:
  - name: checkout
    rules:
      - alert: QueueBacklog
        expr: queue > 50
        annotations:
          source: '{{ $labels.pod }} at {{ $value }}'
""", encoding="utf-8")
        summary = self.record()
        self.assertEqual(summary["recording"]["alerts"][0]["first_firing_offset_ms"], 0)
        checks = json.loads(self.output.read_bytes())["tests"][0]["alert_rule_test"]
        self.assertEqual([case["eval_time"] for case in checks], ["0s", "250ms", "500ms"])
        for check in checks:
            firing, = check["exp_alerts"]
            self.assertEqual(firing["exp_annotations"], {"source": "worker-1 at 90"})
