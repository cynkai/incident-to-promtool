import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demo" / "record"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))
START = "2025-01-01T00:00:00Z"
END = "2025-01-01T00:03:00Z"


@unittest.skipUnless(PROMTOOL, "needs promtool")
class RecordMatrixTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.output = self.root / "queue.test.yml"
        self.rule = self.root / "before.rules.yml"
        shutil.copyfile(DEMO / self.rule.name, self.rule)

    def matrix(self, name, values):
        series = {"metric": {"__name__": "queue"}, "values": values}
        data = {"resultType": "matrix", "result": [series] if values else []}
        (self.root / name).write_text(json.dumps({"status": "success", "data": data}), encoding="utf-8")
        return name

    def record(self, *args, status=0, rule=True, stdin=""):
        rules = ["--rule-file", self.rule.name] if rule else []
        result = subprocess.run([
            sys.executable, "-E", "-S", ROOT / "incident_to_promtool.py", "record", *args, *rules,
            "--promtool", PROMTOOL, "--alertname", "QueueBacklog", "--summary-format", "json", "--output", self.output,
        ], cwd=self.root, input=stdin, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        if status:
            self.assertNotIn("Traceback", result.stderr)
            self.assertEqual(result.stdout, "")
            self.assertFalse(self.output.exists())
            return result.stderr
        native = subprocess.run([PROMTOOL, "test", "rules", self.output], cwd=self.root,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(native.returncode, 0, native.stderr + native.stdout)
        return json.loads(result.stdout), json.loads(self.output.read_bytes())["tests"][0]

    def test_defaults_reproduce_the_original_six_checks_without_a_config_or_extras(self):
        summary, _ = self.record("--matrix", DEMO / "incident.matrix.json")
        self.assertEqual(self.output.read_bytes(), (DEMO / self.output.name).read_bytes())
        self.assertEqual(summary["sampling_mode"], "auto_exact")
        self.assertEqual(summary["evaluation_interval_ms"], 60_000)
        self.assertEqual(summary["recording"]["source"], {"kind": "matrix", "window": "inferred", "matrix_count": 1})

    def test_stdin_and_file_share_one_window_and_each_sample_is_counted_once(self):
        trace = json.loads((DEMO / "incident.matrix.json").read_bytes())
        tail = json.loads(json.dumps(trace))
        for row in trace["data"]["result"]:
            row["values"] = row["values"][:4]
        for row in tail["data"]["result"]:
            row["values"] = row["values"][3:]
        (self.root / "tail.json").write_text(json.dumps(tail), encoding="utf-8")
        summary, _ = self.record("--matrix", "tail.json", "--matrix", "-", stdin=json.dumps(trace))
        self.assertEqual(summary["sample_count"], 18)
        self.assertEqual(summary["recording"]["source"]["matrix_count"], 2)
        self.assertEqual(self.output.read_bytes(), (DEMO / self.output.name).read_bytes())

    def test_stdin_with_explicit_window_and_errors_before_publication(self):
        data = (DEMO / "incident.matrix.json").read_text(encoding="utf-8")
        self.record("--matrix", "-", "--matrix", "-", stdin=data, status=2)
        self.record("--matrix", "-", stdin=data + data, status=1)
        self.record("--matrix", "-", stdin=data.replace("1735689600", "1735689600.0000000000000000001"), status=1)
        summary, _ = self.record("--matrix", "-", "--start", START, "--end", END, stdin=data)
        self.assertEqual(summary["recording"]["source"]["window"], "explicit")
        self.assertEqual((summary["sample_count"], summary["checkpoint_count"]), (12, 4))

    def test_unordered_overlapping_matrices_share_one_exact_millisecond_grid(self):
        self.rule.write_text("groups:\n- name: test\n  rules:\n  - alert: QueueBacklog\n    expr: queue > 100\n",
                             encoding="utf-8")
        a = self.matrix("a.json", [[1735689600.601, "0"], [1735689600.101, "0"],
                                   [1735689600.226, "10"], [1735689600.351, "120"]])
        b = self.matrix("b.json", [[1735689600.851, "140"], [1735689600.351, "120"], [1735689601.101, "0"]])
        summary, group = self.record("--matrix", b, "--matrix", a, "--evaluation-interval", "250ms")
        self.assertEqual(summary["recording"]["source"], {"kind": "matrix", "window": "inferred", "matrix_count": 2})
        self.assertEqual(summary["start"], "2025-01-01T00:00:00.101000+00:00")
        self.assertEqual(summary["end"], "2025-01-01T00:00:01.101000+00:00")
        self.assertEqual(group["start_timestamp"], summary["start"])
        self.assertEqual((summary["sample_count"], group["interval"]), (6, "125ms"))
        self.assertEqual(group["input_series"], [{"series": "queue", "values": "0 10 120 _ 0 _ 140 _ 0"}])
        checks = group["alert_rule_test"]
        self.assertEqual(len(checks), 5)
        self.assertEqual([c["eval_time"] for c in checks if c["exp_alerts"]], ["250ms", "750ms"])

    def test_explicit_bounds_keep_silence_around_a_single_sample(self):
        self.rule.write_text("groups:\n- name: test\n  rules:\n  - alert: QueueBacklog\n"
                             "    expr: max_over_time(queue[1m]) > 100\n", encoding="utf-8")
        sample = self.matrix("one.json", [[1735689660, "120"]])
        summary, group = self.record("--matrix", sample, "--start", START, "--end", END, "--sample-interval", "30s")
        self.assertEqual(summary["recording"]["source"], {"kind": "matrix", "window": "explicit", "matrix_count": 1})
        self.assertEqual((group["interval"], group["input_series"][0]["values"]), ("30s", "_x2 120"))
        self.assertEqual([bool(c["exp_alerts"]) for c in group["alert_rule_test"]], [False, True, False, False])

    def test_inference_rejects_empty_single_timestamp_and_conflicting_data(self):
        empty = self.matrix("empty.json", [])
        one = self.matrix("one.json", [[1735689660, "120"]])
        conflict = self.matrix("conflict.json", [[1735689600, "0"], [1735689660, "110"]])
        for source in (empty, one):
            with self.subTest(source=source):
                self.record("--matrix", source, status=1)
        self.assertIn("conflicting values", self.record("--matrix", one, "--matrix", conflict, status=1))

    def test_inferred_window_enforces_the_recording_budget_including_both_endpoints(self):
        source = self.matrix("long.json", [[1735689600, "120"], [1735689600 + 10_000 * 60, "0"]])
        self.assertIn("10,000", self.record("--matrix", source, status=1))

    def test_ambiguous_options_require_a_single_source_of_capture_settings(self):
        matrix = ("--matrix", DEMO / "incident.matrix.json")
        self.record(*matrix, rule=False, status=2)
        for options in (
            ("--start", START), ("--end", END), ("--selector", "queue"), ("--auto-selectors",), ("--round-up",),
            (DEMO / "record.json", "--start", START, "--end", END),
            (DEMO / "record.json", "--sample-interval", "30s"),
            (DEMO / "record.json", "--evaluation-interval", "1m"),
        ):
            with self.subTest(options=options):
                self.record(*options, *matrix, status=2)
