import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile


CLI = Path(__file__).resolve().parents[1] / "incident_to_promtool.py"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))
RECORDING = " 큐 집계 "
PAGING = "on-call"


class GroupEvaluationOrderTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.incident = {
            "start": "1970-01-01T00:00:00Z", "end": "1970-01-01T00:00:20Z",
            "sample_interval": "10s", "evaluation_interval": "10s",
            "rule_files": ["paging.yml", "recording.yml"],
            "expectations": [{"at": "10s", "alertname": "Pressure", "alerts": [{"labels": {}, "annotations": {}}]}],
        }
        self.config = self.root / "source.json"
        groups = ((PAGING, {"alert": "Pressure", "expr": "derived_depth > 0"}),
                  (RECORDING, {"record": "derived_depth", "expr": "raw_depth"}))
        for filename, (group, rule) in zip(self.incident["rule_files"], groups):
            (self.root / filename).write_text(json.dumps({"groups": [{"name": group, "rules": [rule]}]}), encoding="utf-8")
        matrix = {"status": "success", "data": {"resultType": "matrix", "result": [{
            "metric": {"__name__": "raw_depth"}, "values": [[0, "0"], [10, "1"], [20, "0"]],
        }]}}
        (self.root / "matrix.json").write_text(json.dumps(matrix), encoding="utf-8")

    def cli(self, *args, cwd=None, status=0):
        result = subprocess.run([sys.executable, CLI, *args], cwd=cwd or self.root,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        return result

    @unittest.skipUnless(PROMTOOL, "requires promtool")
    def test_recording_dependency_and_timeline_follow_configured_order(self):
        for index, (order, expected_status, first_firing) in enumerate((
            ([RECORDING, PAGING], 0, 10_000), ([PAGING, RECORDING], 1, 20_000),
        )):
            with self.subTest(order=order):
                self.config.write_text(json.dumps({**self.incident, "group_eval_order": order}), encoding="utf-8")
                fixture = self.root / f"fixture-{index}.yml"
                self.cli(self.config, "--matrix", "matrix.json", "--output", fixture)
                self.assertEqual(json.loads(fixture.read_bytes())["group_eval_order"], order)
                native = subprocess.run([PROMTOOL, "test", "rules", fixture], cwd=self.root,
                                        capture_output=True, text=True, timeout=30)
                self.assertEqual(native.returncode, expected_status, native.stdout + native.stderr)
                if expected_status:
                    self.assertIn("alertname: Pressure, time: 10s", native.stdout + native.stderr)
                timeline = self.cli("timeline", fixture, "--before", "paging.yml", "--before", "recording.yml",
                                    "--after", "paging.yml", "--after", "recording.yml", "--promtool", PROMTOOL,
                                    "--alertname", "Pressure", "--end", "20s", "--format", "json")
                group, = json.loads(timeline.stdout)["groups"]
                self.assertEqual(group["before"]["first_firing_offset_ms"], first_firing)
                self.assertEqual(group["after"]["first_firing_offset_ms"], first_firing)

    def test_absent_empty_partial_and_full_order_survive_portable_regeneration(self):
        for index, fields in enumerate(({}, {"group_eval_order": []}, {"group_eval_order": [PAGING]},
                                        {"group_eval_order": [RECORDING, PAGING]})):
            with self.subTest(fields=fields):
                self.config.write_text(json.dumps({**self.incident, **fields}), encoding="utf-8")
                archive = self.root / f"bundle-{index}.zip"
                self.cli("bundle", self.config, "--matrix", "matrix.json", "--output", archive)
                detached = self.root / f"detached-{index}"
                with ZipFile(archive) as bundle:
                    bundle.extractall(detached)
                for name in ("incident.json", "incident.test.yml"):
                    document = json.loads((detached / name).read_bytes())
                    self.assertEqual({key: document[key] for key in ("group_eval_order",) if key in document}, fields)
                self.cli("incident.json", "--matrix", "incident.matrix.json", "--output", "regenerated.yml", cwd=detached)
                self.assertEqual((detached / "regenerated.yml").read_bytes(), (detached / "incident.test.yml").read_bytes())

    def test_invalid_order_is_rejected_before_capture_or_output(self):
        for value in (None, "recording", {}, [False], [1], [None], [[]], [""], [" \t "], ["broken\ud800"],
                      [PAGING, RECORDING, PAGING]):
            with self.subTest(value=value):
                self.config.write_text(json.dumps({**self.incident, "group_eval_order": value}), encoding="utf-8")
                output = self.root / "fixture.yml"
                failure = self.cli(self.config, "--matrix", "missing.json", "--output", output, status=1)
                self.assertIn("group_eval_order", failure.stderr)
                self.assertNotIn("missing.json", failure.stderr)
                self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
