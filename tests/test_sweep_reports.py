from contextlib import redirect_stdout
from html import unescape
from io import StringIO
from types import SimpleNamespace
import unittest
from xml.etree import ElementTree

from candidate_reports import candidate_junit_report, first_timing_blocker, print_candidate_report
from incident_to_promtool import TimelineReplay, build_comparison_report, build_timeline_report, duration_ms


ALERT = "Queue<east> & west"
VALUES = ("2m", "500ms", "1m")


class SweepReportTests(unittest.TestCase):
    def render(self, passing_values, field="keep_firing_for"):
        sweep = {"alertname": ALERT, "field": field, "passing_values": passing_values}
        candidates = [{"name": value, "parameter_value_ms": duration_ms(value), "passed": value in passing_values}
                      for value in VALUES]
        return self.render_report(sweep, candidates)

    def render_report(self, sweep, candidates, *, candidate_archive=None):
        fixture = SimpleNamespace(path="incident.yml", checkpoints=1, checkpoint_keys=({(ALERT, 0)},),
                                  sha256=None, capture_summary=None)
        for candidate in candidates:
            candidate.setdefault("rule_files", ["queue.yml"])
            failures = {} if candidate["passed"] else {(1, ALERT, 0): "mismatch"}
            candidate["comparison"] = build_comparison_report([fixture], [{}], [failures], None, "strict", None)
        report = {
            "schema_version": 1, "baseline_rule_files": ["queue.yml"], "passed": all(c["passed"] for c in candidates),
            "candidates": candidates,
        }
        if sweep is not None:
            report["sweep"] = sweep
        if candidate_archive is not None:
            report["candidate_archive"] = candidate_archive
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

    def test_for_only_uses_the_single_value_report(self):
        markdown, junit = self.render(["2m"], field="for")
        self.assertIn("Tested <code>for</code> for alert", markdown)
        self.assertIn("| Tested value |", markdown)
        self.assertNotIn("keep_firing_for", unescape(markdown))
        self.assertIn(f"{ALERT}, for=2m", junit.find("testsuite/testcase").get("classname"))

    def test_archived_sweep_reports_fresh_verdicts_in_replay_order_for_a_sparse_selection(self):
        path = "saved <grid>\n|choices.zip"
        archive = {"path": path, "gate": "regressions", "candidate_count": 5,
                   "sweep": {"alertname": ALERT, "fields": ["for", "keep_firing_for"]}}
        names = ["for=1m, keep_firing_for=0s", "for=0s, keep_firing_for=2m"]
        member = f"rules/{'a' * 64}.yml"
        candidates = [{"name": name, "passed": index == 1, "rule_files": [member]} for index, name in enumerate(names)]
        raw, junit = self.render_report(None, candidates, candidate_archive=archive)
        markdown = unescape(raw)
        self.assertNotIn("<grid>", raw)
        self.assertNotIn(ALERT, raw)
        self.assertIn(f"Replayed 2 of 5 previously passing candidates from <code>{path}</code>.", markdown)
        self.assertIn("original checkpoint gate was <code>regressions</code>", markdown)
        self.assertIn(f"original sweep varied <code>for</code> and <code>keep_firing_for</code> for alert "
                      f"<code>{ALERT}</code>", markdown)
        self.assertIn("Current checkpoint gate <code>strict</code>. Overall result **Failed**", markdown)
        self.assertNotIn("Prometheus alert parameter sweep", markdown)
        self.assertLess(markdown.index(f"<code>{names[0]}</code>"), markdown.index(f"<code>{names[1]}</code>"))
        self.assertIn("### First blocking checkpoint per candidate", markdown)
        self.assertEqual((junit.get("tests"), junit.get("failures")), ("2", "1"))
        for suite, name in zip(junit.findall("testsuite"), names, strict=True):
            self.assertIn(name, suite.get("name"))
            self.assertIn(name, suite.find("testcase").get("classname"))

    def test_max_delay_with_no_baseline_is_a_check_wide_blocker(self):
        fixture = SimpleNamespace(path="incident.yml")
        replay = TimelineReplay(fixture, None, [1, 2], 30_000, 4, ALERT, 0, 90_000, 0, None, set())
        check = build_timeline_report(replay, {}, {(1, ALERT, 60_000): "firing"})
        blocker = first_timing_blocker({"timeline": check})
        self.assertEqual(blocker[2:], ("—", "Max delay 0s", "No baseline firing through 90s in any selected group"))

    def test_max_delay_skips_groups_without_baseline_when_another_group_is_late(self):
        fixture = SimpleNamespace(path="incident.yml")
        replay = TimelineReplay(fixture, None, [1, 2], 30_000, 4, ALERT, 0, 90_000, 0, None, set())
        before = {(2, ALERT, 30_000): "firing"}
        after = {(2, ALERT, 60_000): "firing"}
        check = build_timeline_report(replay, before, after)
        blocker = first_timing_blocker({"timeline": check})
        self.assertEqual(blocker[2:], (2, "Max delay 0s", "First firing shifted 30s later"))

    def test_grid_preserves_axis_order_and_identifies_each_pair(self):
        pairs = [("1m", "30s"), ("1m", "0s"), ("0s", "30s"), ("0s", "0s")]
        for winners, cells in (
            ([], ("FAIL | FAIL", "FAIL | FAIL")),
            ([pairs[2]], ("FAIL | FAIL", "PASS | FAIL")),
            ([pairs[0], pairs[3]], ("PASS | FAIL", "FAIL | PASS")),
            (pairs, ("PASS | PASS", "PASS | PASS")),
        ):
            with self.subTest(winners=winners):
                sweep = {"alertname": ALERT, "fields": ["for", "keep_firing_for"], "passing_combinations": []}
                candidates = []
                for hold, retain in pairs:
                    values = {"for": hold, "keep_firing_for": retain}
                    passed = (hold, retain) in winners
                    if passed:
                        sweep["passing_combinations"].append(values)
                    candidates.append({
                        "name": f"for={hold}, keep_firing_for={retain}", "passed": passed, "parameter_values": values,
                        "parameter_values_ms": {field: duration_ms(value) for field, value in values.items()},
                    })
                raw, junit = self.render_report(sweep, candidates)
                markdown = unescape(raw)
                self.assertNotIn(ALERT, raw)
                axes = "<code>for</code> ↓ / <code>keep_firing_for</code> →"
                self.assertIn(f"| {axes} | <code>30s</code> | <code>0s</code> |", markdown)
                self.assertIn(f"| <code>1m</code> | {cells[0]} |\n| <code>0s</code> | {cells[1]} |", markdown)
                if winners:
                    labels = ", ".join(
                        f"<code>for={hold}, keep_firing_for={retain}</code>" for hold, retain in winners
                    )
                    self.assertIn(f"across all fixtures** {labels}.", markdown)
                else:
                    self.assertIn("No tested combination passed every configured gate across all fixtures.", markdown)
                self.assertIn("| Tested combination | Checkpoints matched |", markdown)
                self.assertEqual(junit.get("failures"), str(len(pairs) - len(winners)))
                for suite, (hold, retain) in zip(junit.findall("testsuite"), pairs, strict=True):
                    key = f"{ALERT}, for={hold}, keep_firing_for={retain}"
                    self.assertIn(key, suite.get("name"))
                    self.assertIn(key, suite.find("testcase").get("classname"))
