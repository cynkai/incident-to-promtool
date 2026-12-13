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
DEMO = ROOT / "demo/region"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))
ALERT = "QueueBacklog"
# Reversing the regional demo lowers the threshold and introduces an early east page.
HIGH, LOW = DEMO / "after.rules.yml", DEMO / "before.rules.yml"
RULES = ("--before", HIGH, "--after", LOW)


def group(east, west="0 0 0 0 0", alert=ALERT):
    return {
        "interval": "1m",
        "input_series": [{"series": 'queue{region="east"}', "values": east},
                         {"series": 'queue{region="west"}', "values": west}],
        "alert_rule_test": [{"alertname": alert, "eval_time": "4m", "exp_alerts": []}],
    }


def row(number, before, after, first_before=None, first_after=None):
    return {"group": number, "status": "unexpected_firing" if after else "passed",
            "before_firing_ticks": before, "after_firing_ticks": after,
            "before_first_firing_offset_ms": first_before, "after_first_firing_offset_ms": first_after}


class TimelineQuietTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        cls.cli("bundle", DEMO / "demo.json", "--matrix", DEMO / "incident.matrix.json",
                "--rule-file", HIGH, "--output", "region.zip")
        with ZipFile(cls.root / "region.zip") as archive:
            archive.extract("incident.test.yml", cls.root)
        groups = [group("0 20 20 0 0", "0 20 0 0 0"), group("60 0 0 0 0", alert="Unrelated"),
                  group("60 0 0 0 0"), group("0 0 0 60 0")]
        cls.write("quiet.yml", {"rule_files": ["queue.yml"], "evaluation_interval": "1m", "tests": groups})

    @classmethod
    def write(cls, path, data):
        (cls.root / path).write_text(json.dumps(data), encoding="utf-8")

    @classmethod
    def cli(cls, *args, status=0):
        result = subprocess.run([sys.executable, ROOT / "incident_to_promtool.py", *args], cwd=cls.root,
                                capture_output=True, text=True, timeout=30)
        if result.returncode != status:
            raise AssertionError((result.returncode, result.stdout, result.stderr))
        return result

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_negative_groups_count_ticks_from_zero_even_if_display_starts_later(self):
        args = ("timeline", "quiet.yml", *RULES, "--alertname", ALERT, "--start", "3m", "--end", "4m",
                "--format", "json", "--promtool", PROMTOOL)
        for limit, count in (("0s", 0), ("119999ms", 1), ("2m", 2)):
            with self.subTest(limit=limit):
                report = json.loads(self.cli(*args, "--quiet-through", limit, status=1).stdout)
                self.assertEqual([g["after"]["firing_ticks"] for g in report["groups"]], [0, 0, 1])
                self.assertFalse(report["passed"])
                gate = report["quiet_gate"]
                self.assertEqual(gate["checked_groups"], 3)
                self.assertEqual(gate["groups"], [
                    row(1, 0, count, first_after=60_000 if count else None),
                    row(3, 1, 1, 0, 0), row(4, 0, 0),
                ])

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_quiet_through_end_allows_baseline_firings_in_negative_only_groups(self):
        result = self.cli("timeline", "quiet.yml", "--before", LOW, "--after", HIGH, "--alertname", ALERT,
                          "--match-label", "region=west", "--quiet-through", "4m", "--end", "4m",
                          "--format", "json", "--promtool", PROMTOOL)
        report = json.loads(result.stdout)
        self.assertTrue(report["passed"])
        self.assertEqual(report["quiet_gate"]["groups"], [row(1, 1, 0, first_before=60_000), row(3, 0, 0), row(4, 0, 0)])

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_quiet_only_limit_blocks_early_firing_despite_passing_checkpoints(self):
        for command, args in (
            ("compare", ("incident.test.yml", *RULES)),
            ("compare-bundle", ("region.zip", "--after", LOW)),
            ("compare-candidates", ("incident.test.yml", "--before", HIGH, "--candidate", "early", LOW,
                                    "--candidate", "original", HIGH)),
        ):
            with self.subTest(command=command):
                self.cli(command, *args, "--promtool", PROMTOOL, "--timeline-alertname", ALERT,
                         "--timeline-end", "5m", "--timeline-quiet-through", "2m", "--timeline-match-label",
                         "region=east", "--json-report", command + ".json", "--junit-report", command + ".xml", status=1)
                report = json.loads((self.root / (command + ".json")).read_bytes())
                if command == "compare-candidates":
                    early, original = report["candidates"]
                    self.assertTrue(original["passed"])
                    self.assertFalse(early["passed"])
                    report = early["comparison"]
                self.assertTrue(report["gate"]["passed"])
                gate = report["timeline"]["quiet_gate"]
                self.assertEqual(gate, {"mode": "quiet-through", "quiet_through_ms": 120_000, "passed": False,
                                        "checked_groups": 1, "groups": [row(1, 0, 2, first_after=60_000)]})
                failure, = ElementTree.parse(self.root / (command + ".xml")).findall(".//failure")
                self.assertEqual(failure.get("type"), "quiet-through")
                self.assertEqual(json.loads(failure.text), gate)

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_policy_can_require_quiet_then_firing_and_allow_baseline_noise(self):
        check = {"alertname": ALERT, "end": "5m", "fire_by": "3m", "quiet_through": "2m"}
        self.write("policy.json", {"schema_version": 1, "checks": [
            {**check, "match_labels": {"region": region}} for region in ("east", "west")
        ]})
        self.cli("compare", "incident.test.yml", "--before", LOW, "--after", HIGH, "--timeline-policy", "policy.json",
                 "--promtool", PROMTOOL, "--json-report", "report.json", "--junit-report", "report.xml", status=1)
        policy = json.loads((self.root / "report.json").read_bytes())["timeline_policy"]
        self.assertFalse(policy["passed"])
        east, west = policy["checks"]
        self.assertTrue(east["passed"])
        self.assertEqual(east["quiet_gate"]["groups"], [row(1, 2, 0, first_before=60_000)])
        self.assertFalse(west["quiet_gate"]["passed"])
        self.assertTrue(west["deadline_gate"]["passed"])
        failure, = ElementTree.parse(self.root / "report.xml").findall(".//failure")
        self.assertEqual(json.loads(failure.text)["quiet_gate"], west["quiet_gate"])

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_exactly_one_possible_firing_tick_between_quiet_window_and_deadline(self):
        result = self.cli("timeline", "incident.test.yml", *RULES, "--alertname", ALERT, "--end", "5m",
                          "--match-label", "region=east", "--quiet-through", "59s", "--fire-by", "1m",
                          "--format", "json", "--promtool", PROMTOOL)
        report = json.loads(result.stdout)
        self.assertTrue(report["passed"])
        self.assertEqual(report["quiet_gate"]["groups"], [row(1, 0, 0)])
        self.assertEqual(report["deadline_gate"]["groups"][0]["after_first_firing_offset_ms"], 60_000)

    def test_positive_gates_need_room_on_the_evaluation_grid_after_quiet_period(self):
        for limit, gate, value in (("1m", "--fire-by", "90s"), ("1m", "--resolve-by", "2m"),
                                   ("5m", "--max-refires", "0"), ("5m", "--max-delay", "10m")):
            with self.subTest(gate=gate):
                result = self.cli("timeline", "incident.test.yml", *RULES, "--alertname", ALERT, "--end", "5m",
                                  "--quiet-through", limit, gate, value, "--promtool", "missing-engine", status=2)
                self.assertIn("quiet-through", result.stderr)
                self.assertNotIn("missing-engine", result.stderr)

    def test_invalid_windows_fail_before_replay_or_output(self):
        for limit, fire_by in (("6m", None), ("1m", "1m"), ("2m", "1m"), ("-1s", None)):
            with self.subTest(limit=limit, fire_by=fire_by):
                extra = ["--fire-by", fire_by] if fire_by else []
                result = self.cli("timeline", "incident.test.yml", *RULES, "--alertname", ALERT, "--end", "5m",
                                  f"--quiet-through={limit}", *extra, "--promtool", "missing-engine", status=2)
                self.assertRegex(result.stderr, "quiet-through must|invalid duration")
                self.assertNotIn("missing-engine", result.stderr)
        for limit in (False, None, 0, "6m", "1s"):
            with self.subTest(policy_limit=limit):
                check = {"alertname": ALERT, "end": "5m", "quiet_through": limit, "fire_by": "1s"}
                self.write("invalid.json", {"schema_version": 1, "checks": [check]})
                result = self.cli("compare", "incident.test.yml", *RULES, "--timeline-policy", "invalid.json",
                                  "--promtool", "missing-engine", "--json-report", "bad-output.json", status=2)
                self.assertIn("check 1", result.stderr)
                self.assertFalse((self.root / "bad-output.json").exists())
