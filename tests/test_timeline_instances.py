import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))
DEMO = ROOT / "demo/region"
HIGH, LOW = DEMO / "after.rules.yml", DEMO / "before.rules.yml"
ALERT = "QueueBacklog"
RULES = ("--before", "one.yml", "--after", "overlap.yml")


def group(east_a, east_b, west, *, alert=ALERT):
    series = [
        {"series": f'queue{{region="{region}", pod="{pod}", pool="input"}}', "values": values}
        for region, pod, values in (("east", "a", east_a), ("east", "b", east_b), ("west", "c", west))
    ]
    return {"interval": "1m", "input_series": series,
            "alert_rule_test": [{"alertname": alert, "eval_time": "4m", "exp_alerts": []}]}


def peak_row(number, before, after, *, first=None, count=None, ticks=0):
    return {
        "group": number, "status": "too_many_instances" if ticks else "passed",
        "before_peak": before[0], "before_peak_offset_ms": before[1],
        "after_peak": after[0], "after_peak_offset_ms": after[1],
        "first_excess_offset_ms": first, "first_excess_count": count, "excess_ticks": ticks,
    }


class TimelineInstanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)

        # Two rules can emit the same final labels with different annotations.
        def rule(name, threshold):
            return {"name": name, "rules": [{"alert": ALERT, "expr": f"queue > {threshold}",
                                             "labels": {"pool": "alerts"}, "annotations": {"origin": name}}]}

        high = rule("high", 100)
        cls.write("one.yml", {"groups": [high]})
        cls.write("overlap.yml", {"groups": [high, rule("low", 10)]})
        quiet = "0 0 0 0 0"
        cls.write("pods.yml", {"evaluation_interval": "1m", "rule_files": ["one.yml"], "tests": [
            group("200 200 200 200 0", "20 20 20 0 0", "0 20 20 0 0"),
            group(quiet, quiet, quiet, alert="Other"),
            group("20 0 0 0 0", "0 20 0 0 0", "0 0 20 0 0"),
            group(quiet, quiet, quiet),
        ]})
        cls.cli("bundle", DEMO / "demo.json", "--matrix", DEMO / "incident.matrix.json",
                "--rule-file", HIGH, "--output", "region.zip")
        with ZipFile(cls.root / "region.zip") as archive:
            archive.extract("incident.test.yml", cls.root)

    @classmethod
    def write(cls, path, data):
        (cls.root / path).write_text(json.dumps(data), encoding="utf-8")

    @classmethod
    def cli(cls, *args, status=0):
        result = subprocess.run([sys.executable, ROOT / "incident_to_promtool.py", *args], cwd=cls.root,
                                capture_output=True, text=True, timeout=30)
        if result.returncode != status or "Traceback (most recent call last)" in result.stderr:
            raise AssertionError((result.returncode, result.stdout, result.stderr))
        return result

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_distinct_label_sets_per_tick_include_history_and_preserve_display(self):
        args = ("timeline", "pods.yml", *RULES, "--alertname", ALERT, "--start", "3m", "--end", "4m",
                "--format", "json", "--promtool", PROMTOOL)
        original = json.loads(self.cli(*args).stdout)
        self.assertNotIn("instance_gate", original)
        report = json.loads(self.cli(*args, "--max-firing-instances", "1", status=1).stdout)
        self.assertEqual(report["groups"], original["groups"])
        self.assertEqual([g["after"]["firing_ticks"] for g in report["groups"]], [1, 0, 0])
        self.assertFalse(report["passed"])
        # Group 1 has 2, 3, 3, 1, 0 distinct instances. Group 3 hands off across pods.
        self.assertEqual(report["instance_gate"], {
            "mode": "max-firing-instances", "max_firing_instances": 1, "passed": False, "checked_groups": 3,
            "groups": [
                peak_row(1, (1, 0), (3, 60_000), first=0, count=2, ticks=3),
                peak_row(3, (0, None), (1, 0)),
                peak_row(4, (0, None), (0, None)),
            ],
        })

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_zero_limit_applies_to_proposal_even_with_regressions_gate(self):
        result = self.cli("timeline", "pods.yml", "--before", "overlap.yml", "--after", "one.yml",
                          "--alertname", ALERT, "--match-label", "region=west", "--max-firing-instances", "0",
                          "--quiet-through", "4m", "--end", "4m", "--format", "json", "--promtool", PROMTOOL)
        report = json.loads(result.stdout)
        self.assertTrue(report["passed"])
        self.assertEqual(report["instance_gate"]["groups"], [
            peak_row(1, (1, 60_000), (0, None)), peak_row(3, (1, 120_000), (0, None)),
            peak_row(4, (0, None), (0, None)),
        ])
        self.cli("compare", "pods.yml", "--before", "overlap.yml", "--after", "overlap.yml",
                 "--timeline-alertname", ALERT, "--timeline-match-label", "region=west",
                 "--timeline-end", "4m", "--timeline-max-firing-instances", "0", "--gate", "regressions",
                 "--json-report", "unchanged.json", "--promtool", PROMTOOL, status=1)
        unchanged = json.loads((self.root / "unchanged.json").read_bytes())
        self.assertTrue(unchanged["gate"]["passed"])
        self.assertEqual(unchanged["timeline"]["instance_gate"]["groups"][0],
                         peak_row(1, (1, 60_000), (1, 60_000), first=60_000, count=1, ticks=2))

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_policy_counts_after_rule_label_overrides_and_combines_selectors(self):
        self.write("scope.json", {"schema_version": 1, "checks": [
            {"alertname": ALERT, "end": "4m", "match_labels": labels, "max_firing_instances": limit}
            for labels, limit in (({"pool": "alerts", "region": "east"}, 1), ({"pool": "alerts", "region": "west"}, 1),
                                  ({"pool": "input"}, 0))
        ]})
        self.cli("compare", "pods.yml", *RULES, "--timeline-policy", "scope.json", "--promtool", PROMTOOL,
                 "--json-report", "policy.json", status=1)
        report = json.loads((self.root / "policy.json").read_bytes())
        self.assertTrue(report["gate"]["passed"])
        policy = report["timeline_policy"]
        self.assertFalse(policy["passed"])
        east, west, original = policy["checks"]
        self.assertEqual(east["instance_gate"]["groups"][0], peak_row(1, (1, 0), (2, 0), first=0, count=2, ticks=3))
        self.assertTrue(west["passed"])
        self.assertEqual(west["instance_gate"]["groups"][0], peak_row(1, (0, None), (1, 60_000)))
        self.assertTrue(original["passed"])
        self.assertEqual(original["instance_gate"]["max_firing_instances"], 0)

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_excess_at_end_fails_all_comparisons_even_when_checkpoints_pass(self):
        for command, args in (
            ("compare", ("incident.test.yml", "--before", HIGH, "--after", LOW)),
            ("compare-bundle", ("region.zip", "--after", LOW)),
            ("compare-candidates", ("incident.test.yml", "--before", HIGH, "--candidate", "both", LOW,
                                    "--candidate", "west", HIGH)),
        ):
            with self.subTest(command=command):
                self.cli(command, *args, "--promtool", PROMTOOL, "--timeline-alertname", ALERT, "--timeline-end", "1m",
                         "--timeline-max-firing-instances", "1", "--json-report", command + ".json",
                         "--junit-report", command + ".xml", status=1)
                report = json.loads((self.root / (command + ".json")).read_bytes())
                if command == "compare-candidates":
                    both, west = report["candidates"]
                    self.assertTrue(west["passed"])
                    self.assertFalse(both["passed"])
                    report = both["comparison"]
                self.assertTrue(report["gate"]["passed"])
                gate = report["timeline"]["instance_gate"]
                self.assertEqual(gate["groups"], [
                    peak_row(1, (1, 60_000), (2, 60_000), first=60_000, count=2, ticks=1),
                ])
                failure, = ElementTree.parse(self.root / (command + ".xml")).findall(".//failure")
                self.assertEqual(failure.get("type"), "max-firing-instances")
                self.assertEqual(json.loads(failure.text), gate)

    def test_invalid_or_conflicting_limits_fail_before_replay(self):
        args = ("timeline", "incident.test.yml", "--before", HIGH, "--after", LOW,
                "--alertname", ALERT, "--end", "5m", "--promtool", "missing-engine")
        for options in (("-1",), ("1.5",), ("0", "--fire-by", "1m"), ("0", "--resolve-by", "4m"),
                        ("0", "--max-refires", "0"), ("0", "--max-delay", "1m")):
            with self.subTest(options=options):
                result = self.cli(*args, "--max-firing-instances", *options, status=2)
                self.assertIn("max-firing-instances", result.stderr)
                self.assertNotIn("missing-engine", result.stderr)
        for limit in (False, None, -1, 1.0, "1"):
            with self.subTest(limit=limit):
                check = {"alertname": ALERT, "end": "4m", "max_firing_instances": limit}
                self.write("invalid.json", {"schema_version": 1, "checks": [check]})
                result = self.cli("compare", "pods.yml", *RULES, "--timeline-policy", "invalid.json",
                                  "--promtool", "missing-engine", "--json-report", "bad.json", status=2)
                self.assertIn("check 1", result.stderr)
                self.assertIn("max_firing_instances", result.stderr.replace("-", "_"))
                self.assertFalse((self.root / "bad.json").exists())
