import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from incident_to_promtool import series_name, string_map


CLI = Path(__file__).resolve().parents[1] / "incident_to_promtool.py"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))


class UTF8SeriesTests(unittest.TestCase):
    def test_legacy_identifiers_and_reserved_metric_prefixes(self):
        self.assertEqual(series_name({"__name__": "up"}), "up")
        self.assertEqual(series_name({"zone": "서울", "__name__": "svc:requests", "a": "1"}),
                         'svc:requests{a="1",zone="서울"}')
        for metric in ("on", "IgnOring", "group_left", "group_right", "bool", "atan2", "NaN", "INF", "9μs"):
            with self.subTest(metric=metric):
                self.assertEqual(series_name({"__name__": metric}), '{__name__="' + metric + '"}')

    def test_empty_names_and_surrogate_code_points_are_rejected(self):
        for labels in ({"__name__": ""}, {"__name__": "m", "": "v"}, {"__name__": "m\udfff"},
                       {"__name__": "m", "k\ud800": "v"}, {"__name__": "m", "k": "v\ud800"}):
            with self.subTest(labels=labels), self.assertRaises(ValueError):
                series_name(labels)
        with self.assertRaisesRegex(ValueError, "external_labels.*UTF-8"):
            string_map({"cluster.name": "\ud800"}, "external_labels", check_names=True)

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_generated_fixtures_replay_direct_and_delivered_utf8_labels(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            # NEL is a YAML line break, DEL is forbidden raw in YAML, and the emoji
            # cannot be encoded as a UTF-16 surrogate pair in a PromQL string.
            labels = {"k8s.namespace.name": "결제", "note.🚒": "east\x85\x7f🚒", 'quoted"\\key': "a\nb"}
            metric = "system.cpu.utilization"
            selector = '{__name__="system.cpu.utilization","k8s.namespace.name"="결제","note.🚒"="east\\u0085\\u007f🚒"}'
            rules = {"groups": [{"name": "otel", "rules": [{"alert": "CpuSaturation", "expr": selector + " > 0.9"}]}]}
            matrix = {"status": "success", "data": {"resultType": "matrix", "result": [
                {"metric": {"__name__": metric, **labels}, "values": [[1735689600, "0.3"], [1735689660, "0.95"]]},
            ]}}
            webhook = {"version": "4", "alerts": [{"status": "firing", "labels": {
                "alertname": "CpuSaturation", "delivery.cluster": "edge", **labels,
            }}]}
            for filename, document in (("rules.yml", rules), ("matrix.json", matrix), ("webhook.json", webhook)):
                (root / filename).write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")

            def run(command):
                result = subprocess.run(command, cwd=root, capture_output=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
                return result

            for index, expectation in enumerate((
                {"alerts": [{"labels": labels}]}, {"alertmanager_webhook": "webhook.json", "drop_labels": ["delivery.cluster"]},
            )):
                with self.subTest(expectation=index):
                    incident = {"start": "2025-01-01T00:00:00Z", "end": "2025-01-01T00:01:00Z",
                                "evaluation_interval": "1m", "sample_interval": "1m", "rule_files": ["rules.yml"],
                                "expectations": [{"at": "0s", "alertname": "CpuSaturation", "alerts": []},
                                                 {"at": "1m", "alertname": "CpuSaturation", **expectation}]}
                    (root / "incident.json").write_text(json.dumps(incident), encoding="utf-8")
                    fixture = f"case-{index}.yml"
                    run([sys.executable, CLI, "incident.json", "--matrix", "matrix.json", "--output", fixture])
                    generated, = json.loads((root / fixture).read_bytes())["tests"]
                    self.assertEqual(generated["alert_rule_test"][1]["exp_alerts"], [{"exp_labels": labels, "exp_annotations": {}}])
                    row, = generated["input_series"]
                    self.assertTrue(row["series"].startswith('{__name__="system.cpu.utilization","k8s.namespace.name"="결제"'))
                    self.assertIn("SUCCESS", run([PROMTOOL, "test", "rules", fixture]).stdout.decode())
                    self.assertIn(b"Passed", run([sys.executable, CLI, "compare", fixture, "--before", "rules.yml",
                                                  "--after", "rules.yml", "--promtool", PROMTOOL]).stdout)
