import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree

from timeline_labels import firing_labels_match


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
    def test_requires_all_labels_on_one_instance_and_ignores_annotations(self):
        for prefix in ("", "    name: queue, 1,\n"):
            detail = prefix + PROBE
            self.assertTrue(firing_labels_match(detail, "Backlog", {"service": "public", "region": "west"}))
            self.assertFalse(firing_labels_match(detail, "Backlog", {"service": "private", "region": "west"}))
            self.assertFalse(firing_labels_match(detail, "Backlog", {"other": ""}))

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
