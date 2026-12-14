import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from xml.etree import ElementTree

from incident_to_promtool import firing_observations, format_varying_labels
from timeline_labels import firing_instance_count, firing_labels_match


CLI = Path(__file__).resolve().parents[1] / "incident_to_promtool.py"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))
PROBE = (
    "    alertname: Backlog, time: 1m30s, \n        exp:[], \n        got:[\n"
    "            0:\n"
    '              Labels:{alertname="Backlog", region="east", service="private"}\n'
    '              Annotations:{note="Labels:{region=\\"west\\"}\\n        got:["},\n'
    "            1:\n"
    '              Labels:{alertname="Backlog", region="west", service="public"}\n'
    "              Annotations:{}\n"
    "            ]"
)


class TimelineFiringLabelTests(unittest.TestCase):
    def test_distinct_instances_use_tick_order_and_the_first_full_breach_count(self):
        # promtool's JUnit failure order is not part of the timeline contract.
        replay = SimpleNamespace(group_numbers=[1], max_distinct_instances=1,
                                 max_firing_instances=2, match_labels=None)
        later = PROBE.replace("1m30s", "2m").replace('region="west"', 'region="south"')
        probes = {(1, "Backlog", 120_000): later, (1, "Backlog", 90_000): PROBE}
        group, = firing_observations(probes, replay)
        self.assertEqual(group.ticks, [(90_000, 2), (120_000, 2)])
        self.assertEqual(group.distinct, 3)
        self.assertEqual(group.varying_labels, ["region", "service"])
        self.assertEqual((group.first_excess_offset_ms, group.first_excess_count), (90_000, 2))

    def test_varying_labels_keep_control_bytes_out_of_markdown(self):
        self.assertEqual(format_varying_labels(["  "]), '<code>"  "</code>')
        rendered = format_varying_labels(["pod", "zone\x1b\n|"])
        self.assertIn("<code>pod</code>", rendered)
        self.assertNotIn("\x1b", rendered)
        self.assertNotIn("\n", rendered)
        self.assertNotIn("|", rendered)

    def test_requires_all_labels_on_one_instance_and_ignores_annotations(self):
        for prefix in ("", "    name: queue, 1,\n"):
            detail = prefix + PROBE
            self.assertTrue(firing_labels_match(detail, "Backlog", {"service": "public", "region": "west"}))
            self.assertFalse(firing_labels_match(detail, "Backlog", {"service": "private", "region": "west"}))
            self.assertFalse(firing_labels_match(detail, "Backlog", {"other": ""}))
            self.assertEqual(firing_instance_count(detail, "Backlog"), 2)
            self.assertEqual(firing_instance_count(detail, "Backlog", {"region": "west"}), 1)
            self.assertEqual(firing_instance_count(detail, "Backlog", {"region": "west", "service": "private"}), 0)

    def test_equivalent_labels_use_one_identity_regardless_of_encoding_or_order(self):
        repeated = PROBE.replace('alertname="Backlog", region="west", service="public"',
                                 r'service="private", "region"="\u0065ast", alertname="Backlog"')
        self.assertEqual(firing_instance_count(repeated, "Backlog"), 1)
        self.assertEqual(firing_instance_count(repeated, "Backlog", {"region": "east"}), 1)
        distinct = repeated.replace('service="private"', 'service="other"', 1)
        self.assertEqual(firing_instance_count(distinct, "Backlog", {"region": "east"}), 2)

    def test_unknown_or_incomplete_diagnostics_fail_even_after_an_earlier_match(self):
        for broken in (
            PROBE.replace("Backlog", "Another", 1), PROBE.replace("exp:[]", "exp:[x]"),
            PROBE.replace("1:\n", "0:\n"), PROBE.replace(",\n            1:", "\n            1:"),
            PROBE.replace('region="west"', 'region="west", region="east"'),
            PROBE.replace('alertname="Backlog", region="west"', 'region="west"'),
            PROBE.replace("Annotations:{}", "Annotations:{bad}"), PROBE[:-1], PROBE + "\nextra",
            *(PROBE.replace('service="public"', 'service=' + value)
              for value in ('private', r'"bad\q"', r'"\ud800"', r'"\U00110000"', '""+str(1)', '"incomplete')),
        ):
            with self.subTest(broken=broken), self.assertRaises(ValueError) as failure:
                firing_labels_match(broken, "Backlog", {"region": "east"})
            self.assertNotIn("private", str(failure.exception))
            for scope in (None, {"region": "east"}, {"region": "missing"}):
                with self.subTest(broken=broken, scope=scope), self.assertRaises(ValueError) as failure:
                    firing_instance_count(broken, "Backlog", scope)
                self.assertNotIn("private", str(failure.exception))

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_native_overlapping_rules_report_duplicate_labels_and_distinct_annotations(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            rules = [
                {"alert": "Backlog", "expr": expr, "annotations": {"note": note}}
                for expr, note in (("queue > 1", "first"), ("queue > 2", "second"), ("queue > 2", "first"))
            ]
            groups = [{"name": f"queues-{i}", "rules": [rule]} for i, rule in enumerate(rules)]
            test = {
                "interval": "1m",
                "input_series": [{"series": f'queue{{pod="{pod}"}}', "values": "0 3"} for pod in ("a", "b")],
                "alert_rule_test": [{"alertname": "Backlog", "eval_time": "1m", "exp_alerts": []}],
            }
            fixture = {"rule_files": ["rules.yml"], "evaluation_interval": "1m", "tests": [test]}
            (root / "rules.yml").write_text(json.dumps({"groups": groups}), encoding="utf-8")
            (root / "fixture.yml").write_text(json.dumps(fixture), encoding="utf-8")
            native = subprocess.run([PROMTOOL, "test", "rules", "--junit=results.xml", "fixture.yml"],
                                    cwd=root, capture_output=True, timeout=30)
            self.assertEqual(native.returncode, 1)
            failure, = ElementTree.parse(root / "results.xml").findall(".//failure")
            self.assertEqual(failure.text.count("Labels:{"), 6)
            self.assertEqual(firing_instance_count(failure.text, "Backlog"), 2)
            self.assertEqual(firing_instance_count(failure.text, "Backlog", {"pod": "a"}), 1)
            self.assertEqual(firing_instance_count(failure.text, "Backlog", {"note": "second"}), 0)

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_native_alert_state_with_offsets_retention_and_quoted_utf8(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            key = 'site."☃\\한글'
            value = 'east, "private" = {a}\n\\\t\x10\u00a0\U000e0001'
            rule = {"alert": "Backlog", "expr": "queue > 1", "keep_firing_for": "2m",
                    "labels": {key: value}, "annotations": {"note": 'Labels:{region="east"}\n        got:['}}
            rules = {"groups": [{"name": "queues", "query_offset": "8m", "rules": [rule]}]}
            group = {
                "name": "checkout & <shared>", "interval": "1m", "start_timestamp": "2025-01-01T00:00:00Z",
                "input_series": [
                    {"series": 'queue{region="east"}', "values": "0 2 0 0 0 0"},
                    {"series": 'queue{region="west"}', "values": "2 2 2 2 2 2"},
                    {"series": 'ALERTS{alertname="Backlog",alertstate="firing",region="east",raw="1"}',
                     "values": "1x13"},
                ],
                "alert_rule_test": [
                    {"alertname": "Backlog", "eval_time": f"{minute}m", "exp_alerts": []}
                    for minute in range(14)
                ],
            }
            fixture = {"rule_files": ["rules.yml"], "evaluation_interval": "1m", "tests": [group]}
            for filename, document in (("rules.yml", rules), ("fixture.yml", fixture)):
                (root / filename).write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
            native = subprocess.run([PROMTOOL, "test", "rules", "--junit=results.xml", "fixture.yml"],
                                    cwd=root, capture_output=True, timeout=30)
            self.assertEqual(native.returncode, 1)
            failures = ElementTree.parse(root / "results.xml").findall(".//failure")
            east = {"region": "east", key: value}
            fired = [f.text.partition("time: ")[2].partition(",")[0] for f in failures
                     if firing_labels_match(f.text, "Backlog", east)]
            self.assertEqual(fired, ["9m", "10m", "11m"])
            self.assertEqual([firing_instance_count(f.text, "Backlog", east) for f in failures],
                             [0, 1, 1, 1, 0, 0])
            self.assertEqual([firing_instance_count(f.text, "Backlog") for f in failures],
                             [1, 2, 2, 2, 1, 1])
            timeline = subprocess.run(
                [sys.executable, CLI, "timeline", "fixture.yml", "--before", "rules.yml", "--after", "rules.yml",
                 "--alertname", "Backlog", "--match-label", "region=east", "--match-label", f"{key}={value}",
                 "--end", "13m", "--promtool", PROMTOOL, "--format", "json"],
                cwd=root, capture_output=True, timeout=30,
            )
            self.assertEqual(timeline.returncode, 0, timeline.stderr.decode(errors="replace"))
            report = json.loads(timeline.stdout)
            self.assertEqual(report["match_labels"], east)
            observed, = report["groups"]
            self.assertEqual(observed["after"], observed["before"])
            self.assertEqual(observed["after"]["firing_intervals"], [
                {"start_offset_ms": 9 * 60_000, "end_offset_ms": 11 * 60_000},
            ])
