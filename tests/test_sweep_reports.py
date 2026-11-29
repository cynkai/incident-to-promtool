from contextlib import redirect_stdout
from html import unescape
from io import StringIO
from types import SimpleNamespace
import unittest
from xml.etree import ElementTree

from candidate_reports import candidate_junit_report, print_candidate_report
from incident_to_promtool import build_comparison_report, duration_ms


ALERT = "Queue<east> & west"
VALUES = ("2m", "500ms", "1m")


class SweepReportTests(unittest.TestCase):
    def render(self, passing_values):
        fixture = SimpleNamespace(path="incident.yml", checkpoints=1, checkpoint_keys=({(ALERT, 0)},),
                                  sha256=None, capture_summary=None)
        candidates = []
        for value in VALUES:
            passed = value in passing_values
            failures = {} if passed else {(1, ALERT, 0): "mismatch"}
            comparison = build_comparison_report([fixture], [{}], [failures], None, "strict", None)
            candidates.append({"name": value, "parameter_value_ms": duration_ms(value), "rule_files": ["queue.yml"],
                               "passed": passed, "comparison": comparison})
        report = {
            "schema_version": 1, "baseline_rule_files": ["queue.yml"], "passed": all(c["passed"] for c in candidates),
            "sweep": {"alertname": ALERT, "field": "keep_firing_for", "passing_values": passing_values},
            "candidates": candidates,
        }
        output = StringIO()
        with redirect_stdout(output):
            print_candidate_report(report)
        return output.getvalue(), ElementTree.fromstring(candidate_junit_report([fixture], report))

    def test_passing_values_preserve_spelling_and_input_order(self):
        raw, junit = self.render(["2m", "500ms"])
        markdown = unescape(raw)
        self.assertNotIn(ALERT, raw)
        self.assertIn(f"Tested <code>keep_firing_for</code> for alert <code>{ALERT}</code>", markdown)
        self.assertIn("across all fixtures** <code>2m</code>, <code>500ms</code>.", markdown)
        self.assertIn("Overall result for all tested values **Failed**", markdown)
        self.assertEqual((junit.get("tests"), junit.get("failures")), ("3", "1"))
        for suite, value in zip(junit.findall("testsuite"), VALUES, strict=True):
            case, = suite.findall("testcase")
            identity = f"{ALERT}, keep_firing_for={value}"
            self.assertIn(identity, suite.get("name"))
            self.assertIn(identity, case.get("classname"))

    def test_no_value_passed(self):
        markdown, junit = self.render([])
        self.assertIn("No tested value passed every configured gate across all fixtures.", markdown)
        self.assertEqual(junit.get("failures"), str(len(VALUES)))
