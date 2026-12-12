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

from incident_to_promtool import comparison_replay_inputs, load_replay_fixture, prepare_policy_timelines


CLI = Path(__file__).resolve().parents[1] / "incident_to_promtool.py"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))
ALERT = "Backlog"
RULES = ("--before", "before.yml", "--after", "after.yml")
TEAM = '결제 "A"\\east=1'


class TimelineLabelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        for name, threshold in (("before", 10), ("after", 50)):
            (cls.root / f"{name}.yml").write_text(
                f"groups:\n- name: queue\n  rules:\n  - alert: {ALERT}\n    expr: queue > {threshold}\n"
                "    labels:\n      severity: page\n      alertstate: customer-state\n", encoding="utf-8",
            )
        rows = []
        alerts = []
        for region, values in (("west", [0, 100, 100, 100, 100, 100]), ("east", [0, 20, 20, 100, 0, 100])):
            labels = {"region": region, "team.name": TEAM}
            rows.append({"metric": {"__name__": "queue", **labels}, "values": [
                [1735689600 + minute * 60, str(value)] for minute, value in enumerate(values)
            ]})
            alerts.append({"labels": {**labels, "severity": "page", "alertstate": "customer-state"}})
        cls.write("matrix.json", {"status": "success", "data": {"resultType": "matrix", "result": rows}})
        cls.write("incident.json", {
            "start": "2025-01-01T00:00:00Z", "end": "2025-01-01T00:05:00Z",
            "evaluation_interval": "1m", "sample_interval": "1m", "rule_files": ["before.yml"],
            "expectations": [{"at": "0s", "alertname": ALERT, "alerts": []},
                             {"at": "3m", "alertname": ALERT, "alerts": alerts}],
        })
        generated = cls.cli("bundle", "incident.json", "--matrix", "matrix.json", "--output", "incident.zip")
        if generated.returncode:
            raise AssertionError(generated.stderr)
        with ZipFile(cls.root / "incident.zip") as archive:
            archive.extractall(cls.root / "offline")

    @classmethod
    def write(cls, filename, data):
        (cls.root / filename).write_text(json.dumps(data), encoding="utf-8")

    @classmethod
    def cli(cls, *args):
        return subprocess.run([sys.executable, CLI, *args], cwd=cls.root, text=True, capture_output=True, timeout=30)

    def timeline(self, *options, end="5m", status=0, fixture="offline/incident.test.yml"):
        result = self.cli("timeline", fixture, *RULES, "--alertname", ALERT, "--end", end,
                          "--promtool", PROMTOOL, "--format", "json", *options)
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        return json.loads(result.stdout)

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_another_firing_region_masks_delay_refires_and_recovery(self):
        limits = ("--fire-by", "1m", "--max-delay", "0s", "--max-refires", "0")
        whole = self.timeline(*limits)
        self.assertNotIn("match_labels", whole)
        self.assertTrue(whole["passed"])
        self.assertEqual(whole["groups"][0]["after"]["firing_ticks"], 5)
        east = self.timeline(*limits, "--match-label", "region=east", status=1)
        self.assertEqual(east["match_labels"], {"region": "east"})
        self.assertEqual(east["groups"][0]["first_firing_delta_ms"], 120_000)
        self.assertEqual(east["groups"][0]["after"]["firing_intervals"], [
            {"start_offset_ms": 180_000, "end_offset_ms": 180_000},
            {"start_offset_ms": 300_000, "end_offset_ms": 300_000},
        ])
        self.assertEqual(east["gate"]["groups"][0]["status"], "delayed")
        self.assertEqual(east["deadline_gate"]["groups"][0]["status"], "late")
        self.assertEqual(east["refire_gate"]["groups"][0]["first_excess_refire_offset_ms"], 300_000)
        resolved = self.timeline("--match-label", "region=east", "--resolve-by", "4m", end="4m")
        self.assertEqual(resolved["resolution_gate"]["groups"][0]["after_resolved_offset_ms"], 240_000)
        self.assertFalse(self.timeline("--resolve-by", "4m", end="4m", status=1)["resolution_gate"]["passed"])

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_all_matchers_apply_to_one_emitted_alert_including_rule_labels(self):
        # Each matcher separately sees a 1m firing, but the particular team in east first fires at 3m.
        fixture = json.loads((self.root / "offline/incident.test.yml").read_bytes())
        group, = fixture["tests"]
        group["input_series"].append({"series": 'queue{region="east","team.name"="staging"}',
                                      "values": "0 100 100 100 100 100"})
        group["alert_rule_test"][1]["exp_alerts"].append({"exp_labels": {
            "region": "east", "team.name": "staging", "severity": "page", "alertstate": "customer-state",
        }})
        self.write("three.yml", fixture)
        east = self.timeline("--match-label", "region=east", "--match-label", f"team.name={TEAM}",
                             "--match-label", "alertstate=customer-state", "--fire-by", "1m", fixture="three.yml", status=1)
        self.assertEqual(east["match_labels"], {"region": "east", "team.name": TEAM, "alertstate": "customer-state"})
        self.assertEqual(east["groups"][0]["after"]["first_firing_offset_ms"], 180_000)

    def test_label_checks_share_probes_only_for_the_same_fixture_and_window(self):
        contents = (self.root / "offline/incident.test.yml").read_bytes()
        paths = ["first.yml", "second.yml"]
        fixtures = [load_replay_fixture(path, contents, None, None) for path in paths]
        check = {"source": paths[0], "alertname": ALERT, "end": "5m", "fire_by": "1m"}
        east = {**check, "match_labels": {"region": "east"}}
        self.write("scopes.json", {"schema_version": 1, "checks": [
            east,
            {**east, "source": paths[1]},
            {**check, "match_labels": {"region": "west"}},
            {**check, "match_labels": {"severity": "page"}, "end": "4m"},
        ]})
        timelines, _ = prepare_policy_timelines(self.root / "scopes.json", fixtures, paths, None, None)
        self.assertEqual(len(timelines), 4)
        staged, rules = comparison_replay_inputs(fixtures, ["first", "second"], timelines)
        self.assertEqual(staged[:2], fixtures)
        self.assertEqual([(probe.path, probe.checkpoints) for probe in staged[2:]], [
            (paths[0], 6), (paths[1], 6), (paths[0], 5),
        ])
        self.assertEqual(rules, ["first", "second", "first", "second", "first"])

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_same_alert_policy_scopes_have_independent_results_and_junit_names(self):
        check = {"alertname": ALERT, "end": "5m", "fire_by": "1m"}
        checks = [check, {**check, "match_labels": {"region": "west"}}, {**check, "match_labels": {"region": "east"}}]
        self.write("limits.json", {"schema_version": 1, "checks": checks})
        result = self.cli("compare", "offline/incident.test.yml", *RULES, "--timeline-policy", "limits.json",
                          "--json-report", "limits-report.json", "--junit-report", "limits.xml", "--promtool", PROMTOOL)
        self.assertEqual(result.returncode, 1, result.stderr)
        doc = json.loads((self.root / "limits-report.json").read_bytes())
        self.assertTrue(doc["gate"]["passed"])
        rows = doc["timeline_policy"]["checks"]
        self.assertEqual([row.get("match_labels") for row in rows], [None, {"region": "west"}, {"region": "east"}])
        self.assertEqual([row["deadline_gate"]["passed"] for row in rows], [True, True, False])
        cases = ElementTree.parse(self.root / "limits.xml").findall(".//testsuite[@name='Alert firing delay']/testcase")
        self.assertEqual(len({case.get("name") for case in cases}), 3)
        failed, = [case for case in cases if case.find("failure") is not None]
        self.assertIn("east", failed.get("name"))
        self.assertIn("west", result.stdout)
        self.assertIn("east", result.stdout)

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_individual_options_reach_each_comparison_path(self):
        for command, inputs in (
            ("compare", ("offline/incident.test.yml", *RULES)),
            ("compare-bundle", ("incident.zip", "--after", "after.yml")),
            ("compare-candidates", ("offline/incident.test.yml", "--before", "before.yml",
                                    "--candidate", "changed", "after.yml", "--candidate", "original", "before.yml")),
        ):
            with self.subTest(command=command):
                filename = f"{command}.json"
                result = self.cli(command, *inputs, "--promtool", PROMTOOL, "--timeline-alertname", ALERT,
                                  "--timeline-end", "5m", "--timeline-fire-by", "1m", "--timeline-match-label",
                                  "region=east", "--json-report", filename)
                self.assertEqual(result.returncode, 1, result.stderr)
                report = json.loads((self.root / filename).read_bytes())
                if command == "compare-candidates":
                    changed, original = report["candidates"]
                    self.assertTrue(original["passed"])
                    report = changed["comparison"]
                self.assertTrue(report["gate"]["passed"])
                self.assertEqual(report["timeline"]["match_labels"], {"region": "east"})
                self.assertEqual(report["timeline"]["deadline_gate"]["groups"][0]["after_first_firing_offset_ms"], 180_000)

    def test_bad_label_inputs_never_publish_a_report(self):
        individual = ("--timeline-alertname", ALERT, "--timeline-end", "5m", "--timeline-fire-by", "1m")
        for value in ("region", "=east", "region=", "alertname=X", "__name__=queue"):
            with self.subTest(value=value):
                self.assert_invalid(*individual, "--timeline-match-label", value)
        self.assert_invalid(*individual, "--timeline-match-label", "region=east", "--timeline-match-label", "region=west")
        self.assert_invalid(*individual, "--timeline-match-label", "region=north")
        self.assert_invalid("--timeline-match-label", "region=west")
        check = {"alertname": ALERT, "end": "5m", "fire_by": "1m"}
        for labels in ({}, None, ["region=east"], {"region": ""}, {"region": 1}, {"alertname": ALERT}):
            with self.subTest(labels=labels):
                self.write("bad.json", {"schema_version": 1, "checks": [{**check, "match_labels": labels}]})
                self.assert_invalid("--timeline-policy", "bad.json")
        scope = {"region": "west", "severity": "page"}
        self.write("bad.json", {"schema_version": 1, "checks": [
            {**check, "match_labels": scope}, {**check, "match_labels": dict(reversed(list(scope.items())))},
        ]})
        self.assert_invalid("--timeline-policy", "bad.json")

    def assert_invalid(self, *options):
        result = self.cli("compare", "offline/incident.test.yml", *RULES, *options,
                          "--promtool", "missing-promtool", "--json-report", "bad-output.json")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertRegex(result.stderr, r"(?i)label|positive|duplicate|timeline")
        self.assertNotIn("missing-promtool", result.stderr)
        self.assertFalse((self.root / "bad-output.json").exists())
