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
ALERT = "QueueBacklog"
KEY = "서버|<명>"
RULES = ("--before", "high.yml", "--after", "low.yml")


def result(group, before, after, *, old_keys=(), new_keys=(), first=None, count=None):
    return {
        "group": group, "status": "passed" if first is None else "too_many_distinct_instances",
        "before_distinct": before, "after_distinct": after,
        "before_varying_labels": list(old_keys), "after_varying_labels": list(new_keys),
        "first_excess_offset_ms": first, "first_excess_count": count,
    }


class DistinctInstancesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        for path, threshold in (("low.yml", 10), ("high.yml", 100)):
            cls.rule(path, threshold, labels={"target": "api"}, annotations={"depth": "private-{{ $value }}"})

        def trace(*series, alert=ALERT):
            return {"interval": "10s", "input_series": list(series),
                    "alert_rule_test": [{"alertname": alert, "eval_time": "60s", "exp_alerts": []}]}

        # The second and third series differ only in the presence of region after the target override.
        a = f'queue{{tenant="one",target="raw-a","{KEY}"="private-a"}}'
        b = f'queue{{tenant="one",target="raw-b","{KEY}"="private-b",region="private-east"}}'
        c = f'queue{{tenant="one",target="raw-c","{KEY}"="private-b"}}'
        d = 'queue{tenant="two",target="raw-d"}'
        cls.write("trace.yml", {"evaluation_interval": "10s", "rule_files": ["high.yml"], "tests": [
            trace({"series": a, "values": "101 0 102 0 53 0 0"},
                  {"series": b, "values": "110 0 0 0 0 0 0"},
                  {"series": c, "values": "0 0 0 20 0 0 0"},
                  {"series": d, "values": "0 0 0 0 0 30 0"}),
            trace(alert="Unrelated"),
            trace({"series": a, "values": "40 0 50 0 60 0 0"}),
            trace(),
        ]})

    @classmethod
    def write(cls, path, data):
        (cls.root / path).write_text(json.dumps(data), encoding="utf-8")

    @classmethod
    def rule(cls, path, threshold, **fields):
        rule = {"alert": ALERT, "expr": f"queue > {threshold}", **fields}
        cls.write(path, {"groups": [{"name": "queue", "rules": [rule]}]})

    def cli(self, *args, status=0, tool=PROMTOOL):
        if tool is not None:
            args = (*args, "--promtool", tool)
        run = subprocess.run([sys.executable, ROOT / "incident_to_promtool.py", *args], cwd=self.root,
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, status, run.stdout + run.stderr)
        self.assertNotIn("Traceback", run.stderr)
        if status == 2:
            self.assertNotIn("missing-engine", run.stderr)
            self.assertIn("max_distinct_instances", run.stderr.replace("-", "_"))
        return run.stdout

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_gaps_changed_annotations_and_display_start_do_not_reset_identity(self):
        args = ("timeline", "trace.yml", *RULES, "--alertname", ALERT, "--start", "40s", "--end", "60s",
                "--format", "json")
        original = json.loads(self.cli(*args))
        self.assertNotIn("distinct_instance_gate", original)
        report = json.loads(self.cli(*args, "--max-distinct-instances", "1", status=1))
        self.assertEqual(report["groups"], original["groups"])
        self.assertEqual([group["after"]["firing_ticks"] for group in report["groups"]], [2, 1, 0])
        self.assertFalse(report["passed"])
        self.assertEqual(report["distinct_instance_gate"], {
            "mode": "max-distinct-instances", "max_distinct_instances": 1, "passed": False, "checked_groups": 3,
            "groups": [
                result(1, 2, 4, old_keys=("region", KEY), new_keys=("region", "tenant", KEY), first=0, count=2),
                result(3, 0, 1), result(4, 0, 0),
            ],
        })

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_shared_policy_probes_filter_on_final_labels_and_only_show_varying_keys(self):
        self.write("policy.json", {"schema_version": 1, "checks": [
            {"alertname": ALERT, "end": "50s", "match_labels": labels, "max_distinct_instances": limit}
            for labels, limit in (({"target": "api", "tenant": "one"}, 2), ({"target": "raw-a"}, 0),
                                  ({"tenant": "two"}, 0))
        ]})
        markdown = self.cli("compare", "trace.yml", *RULES, "--timeline-policy", "policy.json",
                            "--json-report", "review.json", "--junit-report", "review.xml", status=1)
        machine = (self.root / "review.json").read_text(encoding="utf-8")
        xml = (self.root / "review.xml").read_text(encoding="utf-8")
        for output in (markdown, machine, xml):
            self.assertNotIn("private-", output)
        self.assertNotIn(KEY, markdown)
        self.assertIn("서버&#124;&#60;명&#62;", markdown)
        report = json.loads(machine)
        self.assertTrue(report["gate"]["passed"])
        policy = report["timeline_policy"]
        self.assertFalse(policy["passed"])
        one, raw, two = [check["distinct_instance_gate"] for check in policy["checks"]]
        keys = ("region", KEY)
        self.assertEqual(one["groups"][0], result(1, 2, 3, old_keys=keys, new_keys=keys, first=30_000, count=3))
        self.assertTrue(raw["passed"])
        self.assertEqual(two["groups"][0], result(1, 0, 1, first=50_000, count=1))
        failures = ElementTree.fromstring(xml).findall(".//failure")
        self.assertEqual([f.get("type") for f in failures], ["max-distinct-instances"] * 2)
        self.assertEqual([json.loads(f.text) for f in failures], [one, two])

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_dynamic_rule_label_changes_identity_on_a_single_input_series(self):
        demo = ROOT / "demo/missing_rule"
        matrix = json.loads((demo / "incident.matrix.json").read_bytes())
        values = matrix["data"]["result"][0]["values"]
        values[1][1] = values[3][1] = "130"
        self.write("pulse.json", matrix)
        self.rule("static.yml", 100)
        self.rule("dynamic.yml", 100, labels={"depth": "{{ $value }}"})
        self.cli("bundle", demo / "demo.json", "--matrix", "pulse.json", "--rule-file", "static.yml",
                 "--output", "pulse.zip", tool=None)
        with ZipFile(self.root / "pulse.zip") as archive:
            archive.extract("incident.test.yml", self.root)
        for command, args in (
            ("compare-bundle", ("pulse.zip", "--after", "dynamic.yml")),
            ("compare-candidates", ("incident.test.yml", "--before", "static.yml", "--candidate", "dynamic",
                                    "dynamic.yml", "--candidate", "static", "static.yml")),
        ):
            with self.subTest(command=command):
                self.cli(command, *args, "--timeline-alertname", ALERT, "--timeline-end", "4m",
                         "--timeline-max-distinct-instances", "1", "--json-report", command + ".json", status=1)
                report = json.loads((self.root / (command + ".json")).read_bytes())
                if command == "compare-candidates":
                    dynamic, static = report["candidates"]
                    self.assertTrue(static["passed"])
                    self.assertFalse(dynamic["passed"])
                    report = dynamic["comparison"]
                self.assertTrue(report["gate"]["passed"])
                self.assertEqual(report["timeline"]["distinct_instance_gate"]["groups"], [
                    result(1, 1, 2, new_keys=("depth",), first=120_000, count=2),
                ])

    def test_invalid_and_contradictory_limits_fail_before_replay(self):
        for options in (("-1",), ("0.5",), ("0", "--fire-by", "10s"), ("0", "--resolve-by", "20s"),
                        ("0", "--max-refires", "1"), ("0", "--max-delay", "0s")):
            with self.subTest(options=options):
                self.cli("timeline", "trace.yml", *RULES, "--alertname", ALERT, "--end", "60s",
                         "--max-distinct-instances", *options, status=2, tool="missing-engine")
        for limit in (True, None, -1, 1.5, "1"):
            with self.subTest(limit=limit):
                check = {"alertname": ALERT, "end": "60s", "max_distinct_instances": limit}
                self.write("invalid.json", {"schema_version": 1, "checks": [check]})
                self.cli("compare", "trace.yml", *RULES, "--timeline-policy", "invalid.json",
                         "--json-report", "invalid-report.json", status=2, tool="missing-engine")
                self.assertFalse((self.root / "invalid-report.json").exists())
