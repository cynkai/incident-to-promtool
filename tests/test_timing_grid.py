import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "incident_to_promtool.py"
SAMPLES = ROOT / "demo" / "recovery"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))
ALERT = "PaymentQueueBacklog"
FIXTURE, RULES = "queue.test.yml", "baseline.rules.yml"
TIMING = ["--timeline-end=12m", "--timeline-fire-by=2m", "--timeline-resolve-by=8m", "--timeline-max-refires=0"]


@unittest.skipUnless(PROMTOOL and importlib.util.find_spec("yaml"), "timing grids require promtool and PyYAML")
class TimingGridTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "inputs"
        self.source.mkdir()
        # The 1m checkpoint requires a pending alert. The brief dip in the capture tests the firing hold separately.
        incident = json.loads((SAMPLES / "flapping.incident.json").read_bytes())
        incident["expectations"].append({"at": "1m", "alertname": ALERT, "alerts": []})
        (self.source / "incident.json").write_text(json.dumps(incident), encoding="utf-8")
        self.rules = (SAMPLES / RULES).read_bytes() + b"        keep_firing_for: 1m\n"
        (self.source / RULES).write_bytes(self.rules)
        capture = self.cli("incident.json", "--matrix", SAMPLES / "flapping.matrix.json", "--output", FIXTURE)
        self.assertEqual(capture.returncode, 0, capture.stderr)
        self.report, self.junit = self.root / "review.json", self.root / "review.xml"
        self.calls = self.root / "native calls"
        self.proxy = self.root / "promtool"
        self.proxy.write_text(
            f'#!/bin/sh\nprintf "%s\\n" "$3" >> {shlex.quote(str(self.calls))}\nexec {shlex.quote(PROMTOOL)} "$@"\n',
            encoding="utf-8",
        )
        self.proxy.chmod(0o755)

    def cli(self, *arguments):
        return subprocess.run([sys.executable, CLI, *arguments], cwd=self.source, capture_output=True,
                              text=True, timeout=30)

    def sweep(self, *options):
        return self.cli("compare-candidates", FIXTURE, "--before", RULES, *options, *TIMING, "--promtool", self.proxy,
                        "--json-report", self.report, "--junit-report", self.junit)

    def test_grid_preserves_axis_order_and_matches_four_handwritten_comparisons(self):
        originals = {path.name: path.read_bytes() for path in self.source.iterdir()}
        result = self.sweep("--vary-alert", ALERT, "--keep-firing-for", "1m", "--for", "0s",
                            "--keep-firing-for", "0s", "--for", "1m")
        self.assertEqual(result.returncode, 1, result.stderr)
        calls = [Path(line.removeprefix("--junit=")).parent.name for line in self.calls.read_text().splitlines()]
        self.assertEqual(calls, ["before", "after", "after", "after", "after"])
        self.assertEqual({path.name: path.read_bytes() for path in self.source.iterdir()}, originals)
        report = json.loads(self.report.read_bytes())
        self.assertFalse(report["passed"])
        self.assertEqual(report["sweep"], {
            "alertname": ALERT, "fields": ["for", "keep_firing_for"],
            "passing_combinations": [{"for": "1m", "keep_firing_for": "1m"}],
        })
        expected = [
            ("0s", "1m", 60_000, 480_000, 0, 3), ("0s", "0s", 60_000, 420_000, 1, 3),
            ("1m", "1m", 120_000, 480_000, 0, 4), ("1m", "0s", 120_000, 420_000, 1, 4),
        ]
        milliseconds = {"0s": 0, "1m": 60_000}
        for row, (pending, hold, fired, cleared, refires, matched) in zip(report["candidates"], expected, strict=True):
            with self.subTest(pending=pending, hold=hold):
                self.assertEqual(row["name"], f"for={pending}, keep_firing_for={hold}")
                self.assertEqual(row["parameter_values"], {"for": pending, "keep_firing_for": hold})
                self.assertEqual(row["parameter_values_ms"], {
                    "for": milliseconds[pending], "keep_firing_for": milliseconds[hold],
                })
                explicit = self.root / "explicit.yml"
                explicit.write_bytes(self.rules.replace(b"        for: 1m", f"        for: {pending}".encode())
                                     .replace(b"keep_firing_for: 1m", f"keep_firing_for: {hold}".encode()))
                single = self.root / f"single-{pending}-{hold}.json"
                ordinary = self.cli("compare", FIXTURE, "--before", RULES, "--after", explicit, "--timeline-alertname",
                                    ALERT, *TIMING, "--promtool", PROMTOOL, "--json-report", single)
                self.assertEqual(ordinary.returncode, int(not row["passed"]), ordinary.stderr)
                comparison = row["comparison"]
                self.assertEqual(comparison, json.loads(single.read_bytes()))
                self.assertEqual(comparison["summary"]["after"], {"matched": matched, "total": 4})
                timeline = comparison["timeline"]
                self.assertEqual(timeline["deadline_gate"]["groups"][0]["after_first_firing_offset_ms"], fired)
                self.assertEqual(timeline["resolution_gate"]["groups"][0]["after_resolved_offset_ms"], cleared)
                self.assertEqual(timeline["refire_gate"]["groups"][0]["after_refires"], refires)

    def test_for_only_keeps_existing_firing_hold_and_single_axis_report(self):
        result = self.sweep("--vary-alert", ALERT, "--for", "60s", "--for", "0s")
        self.assertEqual(result.returncode, 1, result.stderr)
        report = json.loads(self.report.read_bytes())
        self.assertEqual(report["sweep"], {"alertname": ALERT, "field": "for", "passing_values": ["60s"]})
        self.assertEqual([(row["name"], row["parameter_value_ms"], row["passed"]) for row in report["candidates"]],
                         [("60s", 60_000, True), ("0s", 0, False)])
        for row in report["candidates"]:
            self.assertNotIn("parameter_values", row)
            self.assertNotIn("parameter_values_ms", row)
            timeline = row["comparison"]["timeline"]
            self.assertEqual(timeline["refire_gate"]["groups"][0]["after_refires"], 0)
            self.assertEqual(timeline["resolution_gate"]["groups"][0]["after_resolved_offset_ms"], 480_000)
        self.assertEqual((self.source / RULES).read_bytes(), self.rules)

    def test_invalid_grids_stop_before_native_execution_and_leave_no_partial_output(self):
        for options in (
            ("--vary-alert", ALERT, "--for", "60s", "--for", "1m", "--keep-firing-for", "1m"),
            ("--vary-alert", ALERT, "--for", "1m", "--keep-firing-for", "60s", "--keep-firing-for", "1m"),
            ("--vary-alert", ALERT, "--for", "0s", "--for=1m1h", "--keep-firing-for", "1m"),
            ("--vary-alert", ALERT, "--for", "0s", "--keep-firing-for", "1m", "--keep-firing-for=-1s"),
            ("--candidate", "explicit", RULES, "--for", "0s"),
        ):
            with self.subTest(options=options):
                result = self.sweep(*options, "--timeline-alertname", ALERT)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertFalse(self.calls.exists())
                self.assertFalse(self.report.exists())
                self.assertFalse(self.junit.exists())
