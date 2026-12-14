import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "demo/group_order"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))
YAML = importlib.util.find_spec("yaml")


@unittest.skipUnless(PROMTOOL, "requires promtool")
class RecordRulesTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.output = self.root / "checks" / "test.yml"
        self.output.parent.mkdir()
        config = json.loads((SOURCE / "demo.json").read_bytes())
        del config["expectations"]
        config.update(rule_files=["derived.yml", "paging.yml"], group_eval_order=["paging", "derived"],
                      external_labels={"zone": "east"}, external_url="https://ops.invalid")
        (self.root / "config.json").write_text(json.dumps(config), encoding="utf-8")
        (self.root / "derived.yml").write_text("""groups:
- name: derived
  rules:
  - record: depth
    expr: sum(checkout_queue_depth)
  - alert: Pressure
    expr: depth > 110
    labels: {severity: warning}
""", encoding="utf-8")
        (self.root / "paging.yml").write_text("""groups:
- name: paging
  rules:
  - alert: Pressure
    expr: depth > 100
    labels: {severity: page, zone: '{{ $externalLabels.zone }}'}
    annotations: {link: '{{ $externalURL }}/{{ $value }}'}
  - alert: on
    expr: sum(checkout_queue_depth) > 129
  - alert: Idle
    expr: depth < 0
""", encoding="utf-8")

    def record(self, *args, status=0, isolated=False):
        flags = ["-E", "-S"] if isolated else []
        result = subprocess.run(
            [sys.executable, *flags, ROOT / "incident_to_promtool.py", "record", "config.json",
             "--matrix", SOURCE / "incident.matrix.json", "--output", self.output,
             "--summary-format", "json", "--promtool", PROMTOOL, *args],
            cwd=self.root, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        if status:
            self.assertEqual(result.stdout, "")
            return result.stderr
        native = subprocess.run([PROMTOOL, "test", "rules", self.output], cwd=self.root,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(native.returncode, 0, native.stdout + native.stderr)
        fixture = json.loads(self.output.read_bytes())
        checkpoints = fixture["tests"][0]["alert_rule_test"]
        self.assertEqual(json.loads(result.stdout)["checkpoint_count"], len(checkpoints))
        return checkpoints

    def test_explicit_names_without_yaml_record_both_definitions_and_template_context(self):
        checks = self.record("--alertname", "Pressure", "--alertname", "on", isolated=True)
        states = {(row["alertname"], row["eval_time"]): row["exp_alerts"] for row in checks}
        self.assertEqual(len(checks), 8)
        self.assertEqual(set(states), {(name, f"{t}s") for name in ("Pressure", "on") for t in (0, 60, 120, 180)})
        # The page reads the previous tick's recorded sum because paging runs first.
        warning = {"exp_labels": {"severity": "warning"}, "exp_annotations": {}}
        page = {"exp_labels": {"severity": "page", "zone": "east"},
                "exp_annotations": {"link": "https://ops.invalid/120"}}
        self.assertEqual(states["Pressure", "60s"], [warning])
        self.assertCountEqual(states["Pressure", "120s"], [warning, page])
        self.assertEqual(states["on", "120s"], [{"exp_labels": {}, "exp_annotations": {}}])

    @unittest.skipUnless(YAML, "requires PyYAML")
    def test_discovery_deduplicates_alert_names_and_excludes_recording_rules(self):
        error = self.record("--all-alerts", status=1)
        self.assertIn("Idle", error)
        self.assertFalse(self.output.exists())
        checks = self.record("--all-alerts", "--allow-silent")
        self.assertCountEqual([row["alertname"] for row in checks], ["Pressure", "on", "Idle"] * 4)
        self.assertFalse(any(row["exp_alerts"] for row in checks if row["alertname"] == "Idle"))

    @unittest.skipUnless(YAML, "requires PyYAML")
    def test_silence_must_be_explicit_and_the_alert_must_exist_in_the_selected_files(self):
        error = self.record("--alertname", "Pressure", "--alertname", "Idle", status=1)
        self.assertIn("Idle", error)
        for name in ("depth", "Idle", "Typo"):
            with self.subTest(name=name):
                error = self.record("--allow-silent", "--alertname", name, "--rule-file", "derived.yml", status=1)
                self.assertIn(name, error)
                self.assertFalse(self.output.exists())
        checks = self.record("--allow-silent", "--all-alerts", "--rule-file", "derived.yml")
        self.assertEqual([row["alertname"] for row in checks], ["Pressure"] * 4)

    def test_inventory_options_require_yaml(self):
        for options in (("--all-alerts",), ("--alertname", "Idle", "--allow-silent")):
            with self.subTest(options=options):
                error = self.record(*options, status=1, isolated=True)
                self.assertIn("PyYAML", error)
                self.assertFalse(self.output.exists())

    def test_invalid_selection_and_capture_options_leave_no_fixture(self):
        for status, *options in (
            (2,), (2, "--all-alerts", "--alertname", "Pressure"),
            (2, "--alertname", "on", "--chunk-window", "2m"),
            (1, "--alertname", " "), (1, "--alertname", "on", "--alertname", "on"),
            (1, "--alertname", "Pressure", "--rule-file", "derived.yml", "--rule-file", "./derived.yml"),
            (1, "--alertname", "Pressure", "--max-gap", "59s"),
        ):
            with self.subTest(options=options):
                self.record(*options, status=status)
                self.assertFalse(self.output.exists())

    def test_literal_glob_cannot_substitute_another_rule_file_during_native_replay(self):
        # promtool would select the second file even though the user supplied the first.
        for name in ("derived [x].yml", "derived x.yml"):
            shutil.copyfile(self.root / "derived.yml", self.root / name)
        error = self.record("--alertname", "Pressure", "--rule-file", "derived [x].yml", status=1)
        self.assertIn("glob", error.lower())
        self.assertFalse(self.output.exists())

    def test_existing_fixture_is_never_replaced(self):
        self.output.write_bytes(b"approved fixture")
        error = self.record("--alertname", "Pressure", status=1)
        self.assertIn("exists", error)
        self.assertEqual(self.output.read_bytes(), b"approved fixture")


if __name__ == "__main__":
    unittest.main()
