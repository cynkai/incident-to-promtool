import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree

from prometheus_rules import escape_prometheus_text
from timeline_labels import recorded_alerts


PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))
PROBE = (
    "    name: group, 1,\n"
    "    alertname: Backlog, time: 30s, \n        exp:[], \n        got:[\n"
    "            0:\n"
    '              Labels:{alertname="Backlog"}\n'
    '              Annotations:{},\n'
    "            1:\n"
    '              Labels:{alertname="Backlog", pod="private"}\n'
    r'              Annotations:{alertname="other", "a.b"="\"Labels:{}\"\n        got:[\\\x1b"},' "\n"
    "            2:\n"
    '              Labels:{alertname="Backlog", pod="private"}\n'
    '              Annotations:{note="👋"}\n'
    "            ]"
)


class RecordLabelsTests(unittest.TestCase):
    def test_strips_only_the_alertname_label_and_preserves_all_annotations(self):
        self.assertEqual(recorded_alerts(PROBE, "Backlog"), [
            {"exp_labels": {}, "exp_annotations": {}},
            {"exp_labels": {"pod": "private"},
             "exp_annotations": {"alertname": "other", "a.b": '"Labels:{}"\n        got:[\\\x1b'}},
            {"exp_labels": {"pod": "private"}, "exp_annotations": {"note": "👋"}},
        ])

    def test_rejects_partial_or_ambiguous_observations_without_disclosing_values(self):
        for broken in (
            PROBE.replace("exp:[]", "exp:[x]"),
            PROBE.replace('alertname="Backlog", pod', 'alertname="Different", pod'),
            PROBE.replace('note="👋"', r'note="👋", "\u006eote"="other"'),
            PROBE.replace('note="👋"', r'note="\ud800"'),
            PROBE.replace('note="👋"', r'note="\x80"'),
            PROBE.replace("2:\n", "3:\n"), PROBE[:-1], PROBE + "\nextra",
        ):
            with self.subTest(broken=broken), self.assertRaises(ValueError) as failure:
                recorded_alerts(broken, "Backlog")
            self.assertNotIn("private", str(failure.exception))

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_native_round_trip_with_duplicate_rules_and_rendered_utf8_text(self):
        name = "큐, Backlog"
        key = '센터."a"\t\\동'
        value = "\x00\a\b\f\n\r\t\v\x1f\x7f\xa0\u200d\u2028\u2029\ufffe\U000e0001🙂"
        rules = [
            {"name": f"group-{i}", "rules": [{
                "alert": name, "expr": "queue > 1", "labels": {key: value},
                "annotations": {"note": note, "region": "{{ $labels.region }}", "blank": ""},
            }]}
            for i, note in enumerate(("z", value, value))
        ]
        checkpoint = {"alertname": name, "eval_time": "1m", "exp_alerts": []}
        group = {
            "interval": "1m",
            "input_series": [{"series": f'queue{{region="{r}"}}', "values": "0 3"} for r in ("west", "east")],
            "alert_rule_test": [checkpoint],
        }
        fixture = {"rule_files": ["rules.yml"], "evaluation_interval": "1m", "tests": [group]}
        with TemporaryDirectory() as temporary:
            root = Path(temporary)

            def write(filename, data):
                text = escape_prometheus_text(json.dumps(data, ensure_ascii=False))
                (root / filename).write_text(text, encoding="utf-8")

            def replay(expected_status):
                write("fixture.yml", fixture)
                result = subprocess.run([PROMTOOL, "test", "rules", "--junit=report.xml", "fixture.yml"],
                                        cwd=root, capture_output=True, timeout=30)
                self.assertEqual(result.returncode, expected_status, result.stderr)

            write("rules.yml", {"groups": rules})
            replay(1)
            failure, = ElementTree.parse(root / "report.xml").findall(".//failure")
            alerts = recorded_alerts(failure.text, name)
            self.assertEqual(alerts, [
                {"exp_labels": {key: value, "region": region},
                 "exp_annotations": {"region": region, "note": note, "blank": ""}}
                for region in ("east", "west") for note in (value, value, "z")
            ])
            checkpoint["exp_alerts"] = alerts
            replay(0)
            # Identical instances from overlapping rules still count twice in native tests.
            checkpoint["exp_alerts"] = alerts[1:]
            replay(1)
