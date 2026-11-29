import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from xml.etree import ElementTree


CLI = Path(__file__).resolve().parents[1] / "incident_to_promtool.py"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))
ALERT = "ServicePressureHigh"
BEFORE = "pressure.rules.yml"
AFTER = "pressure with hold.rules.yml"


def gauge_group(values, *, expects_firing=True):
    return {
        "interval": "10s", "input_series": [{"series": "service_pressure", "values": values}],
        "alert_rule_test": [{"eval_time": "10s", "alertname": ALERT,
                             "exp_alerts": [{"exp_labels": {}}] if expects_firing else []}],
    }


def resolution_row(group, status, before_last, before_resolved, after_last, after_resolved):
    return {
        "group": group, "status": status,
        "before_last_firing_offset_ms": before_last, "before_resolved_offset_ms": before_resolved,
        "after_last_firing_offset_ms": after_last, "after_resolved_offset_ms": after_resolved,
    }


class TimelineResolutionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.workspace = Path(temp.name)
        for name, expr, hold in (
            (BEFORE, "service_pressure > 0", ""),
            (AFTER, "service_pressure > 1", "    keep_firing_for: 20s\n"),
        ):
            (cls.workspace / name).write_text(
                f"groups:\n- name: pressure\n  rules:\n  - alert: {ALERT}\n    expr: {expr}\n{hold}", encoding="utf-8",
            )
        first_pulse = gauge_group("0 2 2 0 0 0 0 0 0 0 0")
        refires = gauge_group("0 2 0 0 0 2 0 0 0 0 0")
        final_tick = gauge_group("0 2 0 0 0 0 0 0 0 0 2")
        below_new_threshold = gauge_group("0 1 1 0 0 0 0 0 0 0 0")
        quiet = gauge_group("0 0 0 0 0 0 0 0 0 0 2", expects_firing=False)
        quiet["alert_rule_test"].append({"eval_time": "10s", "alertname": "OtherAlert", "exp_alerts": [{"exp_labels": {}}]})
        for name, groups in (
            ("one pulse.yml", [first_pulse]),
            ("all groups.yml", [first_pulse, refires, final_tick, below_new_threshold, quiet]),
            ("quiet only.yml", [quiet]),
        ):
            (cls.workspace / name).write_text(json.dumps({
                "evaluation_interval": "10s", "rule_files": [BEFORE], "tests": groups,
            }), encoding="utf-8")

    def cli(self, *args):
        return subprocess.run([sys.executable, CLI, *args], cwd=self.workspace, text=True, capture_output=True, timeout=30)

    def timeline(self, fixture, *options, end="100s", promtool=None):
        if promtool is None and PROMTOOL is None:
            self.skipTest("promtool unavailable; set PROMTOOL to its path")
        return self.cli("timeline", fixture, "--before", BEFORE, "--after", AFTER, "--alertname", ALERT,
                        "--end", end, "--format", "json", "--promtool", promtool or PROMTOOL, *options)

    def test_final_recovery_uses_last_firing_and_excludes_quiet_only_groups(self):
        result = self.timeline("all groups.yml", "--resolve-by", "50s")
        self.assertEqual(result.returncode, 1, result.stderr)
        report = json.loads(result.stdout)
        gate = report["resolution_gate"]
        self.assertFalse(report["passed"])
        self.assertFalse(gate["passed"])
        self.assertEqual((gate["resolve_by_ms"], gate["checked_groups"]), (50_000, 4))
        self.assertEqual(gate["groups"], [
            resolution_row(1, "passed", 20_000, 30_000, 40_000, 50_000),
            resolution_row(2, "late", 50_000, 60_000, 70_000, 80_000),
            resolution_row(3, "still_firing", 100_000, None, 100_000, None),
            resolution_row(4, "missing_after", 20_000, 30_000, None, None),
        ])
        self.assertEqual(report["groups"][1]["after"]["firing_intervals"], [
            {"start_offset_ms": 10_000, "end_offset_ms": 30_000},
            {"start_offset_ms": 50_000, "end_offset_ms": 70_000},
        ])
        self.assertEqual(report["groups"][4]["after"]["first_firing_offset_ms"], 100_000)

    def test_recovery_requires_a_quiet_tick_within_the_observation_window(self):
        for end, passed, resolved in (("40s", False, None), ("50s", True, 50_000)):
            with self.subTest(end=end):
                result = self.timeline("one pulse.yml", "--resolve-by", end, end=end)
                self.assertEqual(result.returncode, int(not passed), result.stderr)
                gate = json.loads(result.stdout)["resolution_gate"]
                self.assertEqual(gate["groups"], [
                    resolution_row(1, "passed" if passed else "still_firing", 20_000, 30_000, 40_000, resolved),
                ])

    def test_cropped_window_keeps_full_history_and_compares_the_unrounded_deadline(self):
        for limit, passed in (("50s", True), ("49999ms", False)):
            with self.subTest(limit=limit):
                result = self.timeline("one pulse.yml", "--start", "90s", "--max-delay", "0s",
                                       "--fire-by", "10s", "--resolve-by", limit)
                self.assertEqual(result.returncode, int(not passed), result.stderr)
                report = json.loads(result.stdout)
                self.assertEqual(report["groups"][0]["after"]["firing_intervals"], [])
                self.assertTrue(report["gate"]["passed"])
                self.assertTrue(report["deadline_gate"]["passed"])
                self.assertEqual(report["passed"], passed)
                gate = report["resolution_gate"]
                self.assertEqual(gate["passed"], passed)
                self.assertEqual(gate["resolve_by_ms"], 50_000 if passed else 49_999)
                self.assertEqual(gate["groups"], [
                    resolution_row(1, "passed" if passed else "late", 20_000, 30_000, 40_000, 50_000),
                ])

    def test_timeline_without_a_resolution_deadline_keeps_the_ungated_json_shape(self):
        result = self.timeline("one pulse.yml")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {
            "schema_version": 1, "alertname": ALERT, "fixture_path": "one pulse.yml",
            "evaluation_interval_ms": 10_000,
            "start_offset_ms": 0, "end_offset_ms": 100_000,
            "groups": [{
                "group": 1, "first_firing_delta_ms": 0,
                "before": {"first_firing_offset_ms": 10_000, "firing_ticks": 2,
                           "firing_intervals": [{"start_offset_ms": 10_000, "end_offset_ms": 20_000}]},
                "after": {"first_firing_offset_ms": 10_000, "firing_ticks": 4,
                          "firing_intervals": [{"start_offset_ms": 10_000, "end_offset_ms": 40_000}]},
            }],
        })

    @unittest.skipUnless(PROMTOOL, "promtool unavailable; set PROMTOOL to its path")
    def test_candidate_policy_and_single_compare_publish_the_same_resolution_evidence(self):
        fixture = "one pulse.yml"
        check = {"source": fixture, "alertname": ALERT, "end": "100s", "resolve_by": "30s"}
        (self.workspace / "resolve.json").write_text(json.dumps({"schema_version": 1, "checks": [check]}), encoding="utf-8")
        single = self.cli("compare", fixture, "--before", BEFORE, "--after", AFTER, "--timeline-alertname", ALERT,
                          "--timeline-end", "100s", "--timeline-resolve-by", "30s", "--promtool", PROMTOOL,
                          "--json-report", "compare.json")
        self.assertEqual(single.returncode, 1, single.stderr)
        comparison = json.loads((self.workspace / "compare.json").read_bytes())
        self.assertTrue(comparison["gate"]["passed"])
        resolution = comparison["timeline"]["resolution_gate"]
        self.assertEqual(resolution["groups"], [resolution_row(1, "late", 20_000, 30_000, 40_000, 50_000)])

        run = self.cli("compare-candidates", fixture, "--before", BEFORE, "--candidate", "held", AFTER,
                       "--candidate", "immediate", BEFORE, "--timeline-policy", "resolve.json", "--promtool", PROMTOOL,
                       "--json-report", "candidates.json", "--junit-report", "candidates.xml")
        self.assertEqual(run.returncode, 1, run.stderr)
        self.assertIn("### First observed firing and final resolution", run.stdout)
        self.assertIn("| Baseline final resolution | Timing checks |", run.stdout)
        self.assertIn("| 30s | Resolve by 30s — Resolved at 50s (Late) |", run.stdout)
        self.assertIn("| 30s | Resolve by 30s — Resolved at 30s (Passed) |", run.stdout)
        report = json.loads((self.workspace / "candidates.json").read_bytes())
        self.assertFalse(report["passed"])
        held, immediate = report["candidates"]
        self.assertFalse(held["passed"])
        self.assertTrue(immediate["passed"])
        policy = held["comparison"]["timeline_policy"]
        self.assertFalse(policy["passed"])
        self.assertEqual(policy["checks"][0]["resolution_gate"], resolution)
        junit = ElementTree.parse(self.workspace / "candidates.xml").getroot()
        self.assertEqual((junit.get("tests"), junit.get("failures")), ("4", "1"))
        failure, = junit.findall(".//failure")
        self.assertEqual(failure.get("type"), "resolve-by")
        self.assertEqual(json.loads(failure.text), resolution)

    def test_invalid_resolution_deadline_fails_before_promtool(self):
        marker = self.workspace / "ran-promtool"
        stub = self.workspace / "preflight promtool"
        stub.write_text(f"#!/bin/sh\n: > {shlex.quote(str(marker))}\nexit 1\n", encoding="utf-8")
        stub.chmod(0o755)
        for fixture, limit, reason in (("quiet only.yml", "30s", "positive"), ("one pulse.yml", "100001ms", "end")):
            with self.subTest(fixture=fixture):
                result = self.timeline(fixture, "--resolve-by", limit, promtool=stub)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertIn(reason, result.stderr.lower())
                self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main()
