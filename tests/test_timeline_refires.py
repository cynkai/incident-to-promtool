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
ALERT = "QueuePressure"
HELD = "held.rules.yml"
IMMEDIATE = "immediate.rules.yml"
PULSES = "handoff and pulses.yml"


def pool_group(west, east, *, expects_firing=True):
    return {
        "interval": "10s",
        "input_series": [
            {"series": 'queue_depth{pool="west"}', "values": west},
            {"series": 'queue_depth{pool="east"}', "values": east},
        ],
        "alert_rule_test": [{"alertname": ALERT, "eval_time": "10s",
                             "exp_alerts": [{"exp_labels": {"pool": "west"}}] if expects_firing else []}],
    }


def refire_row(group, status, before, after, first_excess=None):
    return {"group": group, "status": status, "before_refires": before, "after_refires": after,
            "first_excess_refire_offset_ms": first_excess}


class TimelineRefireTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.workspace = Path(temp.name)
        for filename, expr, hold in (
            (HELD, "queue_depth > 0", "    keep_firing_for: 30s\n"),
            (IMMEDIATE, "queue_depth > 1", ""),
            ("silent.rules.yml", "queue_depth < 0", ""),
        ):
            (cls.workspace / filename).write_text(
                f"groups:\n- name: queue\n  rules:\n  - alert: {ALERT}\n    expr: {expr}\n{hold}", encoding="utf-8",
            )
        pulses = pool_group("0 2 2 0 0 0 0 2 0 0", "0 0 2 2 0 2 0 0 0 0")
        handoff = pool_group("0 2 0 2 0 0 0 0 0 0", "0 0 2 0 0 0 0 0 0 0")
        absent = pool_group("0 1 0 0 0 0 0 0 0 0", "0 0 0 0 0 0 0 0 0 0")
        quiet = pool_group("0 0 2 0 2 0 2 0 0 0", "0 0 0 0 0 0 0 0 0 0", expects_firing=False)
        quiet["alert_rule_test"].append({"alertname": "DifferentAlert", "eval_time": "10s", "exp_alerts": [{}]})
        for filename, groups in ((PULSES, [pulses]), ("four groups.yml", [pulses, handoff, absent, quiet]),
                                 ("quiet only.yml", [quiet])):
            (cls.workspace / filename).write_text(json.dumps({
                "evaluation_interval": "10s", "rule_files": [HELD], "tests": groups,
            }), encoding="utf-8")

    def cli(self, *args):
        return subprocess.run([sys.executable, CLI, *args], cwd=self.workspace, text=True, capture_output=True, timeout=30)

    def timeline(self, fixture, *options, end="90s", before=HELD, after=IMMEDIATE, promtool=None):
        if promtool is None and PROMTOOL is None:
            self.skipTest("promtool unavailable; set PROMTOOL to its path")
        return self.cli("timeline", fixture, "--before", before, "--after", after, "--alertname", ALERT,
                        "--end", end, "--promtool", promtool or PROMTOOL, "--format", "json", *options)

    def test_refires_require_quiet_ticks_across_all_instances_of_the_selected_alert(self):
        for cap, excess in ((0, 50_000), (1, 70_000)):
            with self.subTest(cap=cap):
                result = self.timeline("four groups.yml", "--max-refires", str(cap))
                self.assertEqual(result.returncode, 1, result.stderr)
                report = json.loads(result.stdout)
                self.assertFalse(report["passed"])
                self.assertEqual(report["refire_gate"], {
                    "mode": "max-refires", "max_refires": cap, "checked_groups": 3, "passed": False,
                    "groups": [
                        refire_row(1, "too_many_refires", 0, 2, excess),
                        refire_row(2, "passed", 0, 0),
                        refire_row(3, "missing_after", 0, None),
                    ],
                })
                self.assertEqual(len(report["groups"][3]["after"]["firing_intervals"]), 3)

    def test_baseline_refires_are_reported_but_do_not_raise_the_candidate_limit(self):
        for after, count, passed, excess in ((IMMEDIATE, 2, False, 70_000), (HELD, 0, True, None)):
            with self.subTest(after=after):
                result = self.timeline(PULSES, "--max-refires", "1", before=IMMEDIATE, after=after)
                self.assertEqual(result.returncode, int(not passed), result.stderr)
                gate = json.loads(result.stdout)["refire_gate"]
                self.assertEqual(gate["groups"], [
                    refire_row(1, "passed" if passed else "too_many_refires", 2, count, excess),
                ])

    def test_count_includes_history_before_start_and_only_includes_ticks_through_end(self):
        for end, cap, count, passed, excess in (
            ("60s", 1, 1, True, None), ("70s", 1, 2, False, 70_000), ("70s", 2, 2, True, None),
        ):
            with self.subTest(end=end, cap=cap):
                result = self.timeline(PULSES, "--start", "60s", "--max-refires", str(cap), end=end,
                                       before="silent.rules.yml")
                self.assertEqual(result.returncode, int(not passed), result.stderr)
                report = json.loads(result.stdout)
                self.assertEqual(report["groups"][0]["after"]["firing_ticks"], int(end == "70s"))
                self.assertEqual(report["passed"], passed)
                self.assertEqual(report["refire_gate"]["groups"], [
                    refire_row(1, "passed" if passed else "too_many_refires", None, count, excess),
                ])

    def test_other_timing_limits_can_pass_while_the_refire_limit_blocks(self):
        limits = ("--max-delay", "0s", "--fire-by", "10s", "--resolve-by", "80s")
        old = self.timeline(PULSES, *limits)
        self.assertEqual(old.returncode, 0, old.stderr)
        legacy = json.loads(old.stdout)
        self.assertEqual(set(legacy), {
            "schema_version", "fixture_path", "alertname", "evaluation_interval_ms", "start_offset_ms",
            "end_offset_ms", "groups", "gate", "deadline_gate", "resolution_gate", "passed",
        })
        for key in ("gate", "deadline_gate", "resolution_gate"):
            self.assertTrue(legacy[key]["passed"])
        result = self.timeline(PULSES, *limits, "--max-refires", "1")
        self.assertEqual(result.returncode, 1, result.stderr)
        report = json.loads(result.stdout)
        self.assertFalse(report.pop("refire_gate")["passed"])
        self.assertFalse(report["passed"])
        self.assertEqual(report, {**legacy, "passed": False})

    @unittest.skipUnless(PROMTOOL, "promtool unavailable; set PROMTOOL to its path")
    def test_compare_and_candidate_policy_keep_per_group_evidence_in_junit(self):
        result = self.cli(
            "compare", PULSES, "--before", HELD, "--after", IMMEDIATE, "--promtool", PROMTOOL,
            "--timeline-alertname", ALERT, "--timeline-end", "90s", "--timeline-max-refires", "0",
            "--json-report", "compare.json", "--junit-report", "compare.xml",
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        comparison = json.loads((self.workspace / "compare.json").read_bytes())
        self.assertTrue(comparison["gate"]["passed"])
        gate = comparison["timeline"]["refire_gate"]
        self.assertEqual(gate["groups"], [refire_row(1, "too_many_refires", 0, 2, 50_000)])
        root = ElementTree.parse(self.workspace / "compare.xml").getroot()
        self.assertEqual((root.get("tests"), root.get("failures")), ("2", "1"))
        failure, = root.findall(".//failure")
        self.assertEqual(failure.get("type"), "max-refires")
        self.assertEqual(json.loads(failure.text), gate)

        check = {"source": PULSES, "alertname": ALERT, "end": "90s", "max_refires": 0}
        (self.workspace / "refires.json").write_text(json.dumps({"schema_version": 1, "checks": [check]}), encoding="utf-8")
        batch = self.cli(
            "compare-candidates", PULSES, "--before", HELD, "--candidate", "immediate", IMMEDIATE,
            "--candidate", "held", HELD, "--timeline-policy", "refires.json", "--promtool", PROMTOOL,
            "--json-report", "candidates.json",
        )
        self.assertEqual(batch.returncode, 1, batch.stderr)
        report = json.loads((self.workspace / "candidates.json").read_bytes())
        self.assertFalse(report["passed"])
        immediate, held = report["candidates"]
        self.assertFalse(immediate["passed"])
        self.assertTrue(held["passed"])
        self.assertEqual(immediate["comparison"]["timeline_policy"]["checks"][0]["refire_gate"], gate)

    def test_invalid_caps_and_quiet_only_evidence_do_not_start_replay_or_write_reports(self):
        marker = self.workspace / "started"
        stub = self.workspace / "unexpected-promtool"
        stub.write_text(f"#!/bin/sh\n: > {shlex.quote(str(marker))}\nexit 1\n", encoding="utf-8")
        stub.chmod(0o755)
        for fixture, cap, diagnostic in (
            ("quiet only.yml", "0", "positive"), (PULSES, "-1", "max-refires"), (PULSES, "1.5", "max-refires"),
        ):
            with self.subTest(fixture=fixture, cap=cap):
                result = self.timeline(fixture, "--max-refires", cap, promtool=stub)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertIn(diagnostic, result.stderr.lower())
                self.assertFalse(marker.exists())
        for value in (False, True, 1.0, "0", -1):
            with self.subTest(policy_value=repr(value)):
                check = {"alertname": ALERT, "end": "90s", "max_refires": value}
                policy = self.workspace / "invalid.json"
                policy.write_text(json.dumps({"schema_version": 1, "checks": [check]}), encoding="utf-8")
                result = self.cli("compare", PULSES, "--before", HELD, "--after", IMMEDIATE, "--promtool", stub,
                                  "--timeline-policy", policy, "--json-report", "invalid-report.json",
                                  "--junit-report", "invalid-report.xml")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertIn("max_refires", result.stderr.lower().replace("-", "_"))
                for path in (marker, self.workspace / "invalid-report.json", self.workspace / "invalid-report.xml"):
                    self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
