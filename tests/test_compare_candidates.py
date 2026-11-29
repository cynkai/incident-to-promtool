from html import unescape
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
FIRST = "payment.test.yml"
LATER = "later incident.test.yml"
BASELINE = "before.rules.yml"
DEPENDENCY = "payment recording rule.yml"
ALERT = "PaymentErrorsHigh"
LATE = "Z slow & measured"
EARLY = "M early"
BOUNDARY = "A <on deadline>"
BLOCKING = "### First blocking checkpoint per candidate"
TIMING_BLOCKING = "### First blocking timing check per candidate"


@unittest.skipUnless(PROMTOOL, "promtool unavailable; set PROMTOOL to its path")
class CompareCandidatesIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.workspace = Path(temp.name)
        cls.demo = cls.workspace / "exported incident"
        subprocess.run([sys.executable, CLI, "demo", "--output-dir", cls.demo, "--promtool", PROMTOOL],
                       cwd=cls.workspace, check=True, capture_output=True, timeout=30)
        config = json.loads((cls.demo / "demo.json").read_bytes())
        config["expectations"][-1]["at"] = "10m"
        (cls.demo / "later.json").write_text(json.dumps(config), encoding="utf-8")
        summary = cls.cli("later.json", "--matrix", "incident.matrix.json", "--output", LATER, "--summary-format", "json")
        if summary.returncode:
            raise AssertionError(summary.stderr)
        (cls.demo / "later capture.json").write_text(summary.stdout, encoding="utf-8")
        cls.evidence = [FIRST, LATER, "--capture-summary", "capture.json", "--capture-summary", "later capture.json"]

        baseline = (cls.demo / BASELINE).read_text(encoding="utf-8")
        for filename, hold in (("late.yml", "3m31s"), ("boundary.yml", "3m30s")):
            text = baseline.replace("for: 6m", f"for: {hold}").replace(" > 1\n", " > 1 and on() payment_demo_enabled\n")
            (cls.demo / filename).write_text(text, encoding="utf-8")
        (cls.demo / DEPENDENCY).write_text(
            "groups:\n- name: recording\n  rules:\n  - record: payment_demo_enabled\n    expr: vector(1)\n", encoding="utf-8",
        )
        early = baseline.replace('sum(rate(payment_http_requests_total{code="500"}[2m])) > 1', "vector(1)")
        (cls.demo / "early.yml").write_text(early.replace("for: 6m", "for: 0s"), encoding="utf-8")
        checks = [
            {"source": source, "alertname": ALERT, "end": "10m", "fire_by": deadline}
            for source, deadline in ((FIRST, "7m"), (LATER, "10m"))
        ]
        (cls.demo / "policy.json").write_text(json.dumps({"schema_version": 1, "checks": checks}), encoding="utf-8")

    @classmethod
    def cli(cls, *args):
        return subprocess.run([sys.executable, CLI, *args], cwd=cls.demo, text=True, capture_output=True, timeout=30)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.outputs = Path(temp.name)
        self.machine = self.outputs / "review.json"
        self.junit = self.outputs / "review.xml"

    def compare_candidates(self, *args, promtool=PROMTOOL):
        return self.cli("compare-candidates", *self.evidence, "--before", BASELINE, "--promtool", promtool,
                        "--json-report", self.machine, "--junit-report", self.junit, *args)

    def test_mixed_candidates_share_baseline_and_match_independent_reviews(self):
        calls = self.outputs / "native invocations"
        proxy = self.outputs / "counting promtool"
        proxy.write_text(
            f'#!/bin/sh\nprintf "%s %s\\n" "$1" "$2" >> {shlex.quote(str(calls))}\n'
            f'exec {shlex.quote(PROMTOOL)} "$@"\n', encoding="utf-8",
        )
        proxy.chmod(0o755)
        shared = ["--timeline-policy", "policy.json", "--gate", "regressions"]
        result = self.compare_candidates(
            "--candidate", LATE, "late.yml", "--candidate", EARLY, "early.yml",
            "--candidate", BOUNDARY, "boundary.yml", "--candidate", BOUNDARY, DEPENDENCY,
            "--candidate", LATE, DEPENDENCY, *shared, promtool=proxy,
        )
        self.assertEqual(result.returncode, 1, result.stderr + result.stdout)
        self.assertEqual(calls.read_text(encoding="utf-8").splitlines(), ["test rules"] * 4)
        markdown = unescape(result.stdout)
        self.assertIn(f"{LATE}</code> | 3/4 | 0 | 0 | Passed | Failed | Failed |", markdown)
        self.assertIn(f"{EARLY}</code> | 2/4 | 2 | 1 | Failed | Passed | Failed |", markdown)
        self.assertIn(f"{BOUNDARY}</code> | 4/4 | 0 | 1 | Passed | Passed | Passed |", markdown)
        self.assertNotIn(BOUNDARY, result.stdout)
        section = markdown.partition(BLOCKING)[2].partition("\n### ")[0]
        self.assertEqual([line for line in section.splitlines() if line.startswith("| <code>")], [
            f"| <code>{EARLY}</code> | <code>{FIRST}</code> | 1 | <code>{ALERT}</code> | 90s | Newly failed |",
        ])
        timing = markdown.partition(TIMING_BLOCKING)[2].partition("\n### ")[0]
        self.assertEqual([line for line in timing.splitlines() if line.startswith("| <code>")], [
            f"| <code>{LATE}</code> | <code>{FIRST}</code> | <code>{ALERT}</code> | 1 | Fire by 420s | First fired at 450s |",
        ])
        report = json.loads(self.machine.read_bytes())
        self.assertEqual(report["schema_version"], 1)
        self.assertFalse(report["passed"])
        self.assertEqual(report["baseline_rule_files"], [BASELINE])
        self.assertEqual([row["name"] for row in report["candidates"]], [LATE, EARLY, BOUNDARY])
        root = ElementTree.parse(self.junit).getroot()
        cases = root.findall(".//testcase")
        self.assertEqual((root.get("tests"), root.get("failures")), ("18", "3"))
        self.assertEqual((len(cases), len(root.findall(".//failure"))), (18, 3))

        expected = (
            (["late.yml", DEPENDENCY], 450_000, 0, False),
            (["early.yml"], 0, 2, False),
            (["boundary.yml", DEPENDENCY], 420_000, 0, True),
        )
        for index, (row, (rules, offset, newly_failed, passed)) in enumerate(zip(report["candidates"], expected, strict=True)):
            name = row["name"]
            with self.subTest(candidate=name):
                self.assertEqual(row["rule_files"], rules)
                self.assertEqual(row["passed"], passed)
                machine = self.outputs / f"{index}.json"
                junit = self.outputs / f"{index}.xml"
                after = [arg for path in rules for arg in ("--after", path)]
                single = self.cli("compare", *self.evidence, "--before", BASELINE, *after, *shared,
                                  "--promtool", PROMTOOL, "--json-report", machine, "--junit-report", junit)
                self.assertEqual(single.returncode, int(not passed), single.stderr + single.stdout)
                comparison = row["comparison"]
                self.assertEqual(comparison, json.loads(machine.read_bytes()))
                self.assertEqual(comparison["summary"]["newly_failed"], newly_failed)
                self.assertEqual(comparison["gate"], {"mode": "regressions", "passed": newly_failed == 0})
                first, later = comparison["timeline_policy"]["checks"]
                self.assertEqual([first["fixture_path"], later["fixture_path"]], [FIRST, LATER])
                self.assertEqual(first["groups"][0]["after"]["first_firing_offset_ms"], offset)
                self.assertEqual(first["deadline_gate"]["passed"], offset <= 420_000)

                batch_cases = [case for case in cases if name in case.get("classname", "")]
                single_cases = ElementTree.parse(junit).findall(".//testcase")
                self.assertEqual([(case.get("name"), case.findtext("failure")) for case in batch_cases],
                                 [(case.get("name"), case.findtext("failure")) for case in single_cases])

    def test_all_passing_candidates_can_select_one_fixture_for_timing(self):
        result = self.compare_candidates(
            "--candidate", "fast", "after.rules.yml", "--candidate", BOUNDARY, "boundary.yml",
            "--candidate", BOUNDARY, DEPENDENCY, "--timeline-alertname", ALERT, "--timeline-end", "10m",
            "--timeline-fire-by", "7m", "--timeline-fixture", LATER,
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertNotIn(BLOCKING, result.stdout)
        self.assertNotIn(TIMING_BLOCKING, result.stdout)
        report = json.loads(self.machine.read_bytes())
        self.assertTrue(report["passed"])
        for row, offset in zip(report["candidates"], (330_000, 420_000), strict=True):
            self.assertTrue(row["passed"])
            timing = row["comparison"]["timeline"]
            self.assertEqual(timing["fixture_path"], LATER)
            self.assertEqual(timing["groups"][0]["after"]["first_firing_offset_ms"], offset)
        self.assertEqual(ElementTree.parse(self.junit).getroot().get("failures"), "0")

    def test_strict_checkpoint_only_failures_prioritize_new_mismatches(self):
        slow = self.outputs / "slow.yml"
        slow.write_text((self.demo / BASELINE).read_text(encoding="utf-8").replace("for: 6m", "for: 20m"),
                        encoding="utf-8")
        result = self.compare_candidates("--candidate", "baseline hold", BASELINE, "--candidate", "20m hold", slow)
        self.assertEqual(result.returncode, 1, result.stderr + result.stdout)
        section = result.stdout.partition(BLOCKING)[2]
        self.assertEqual([line for line in section.splitlines() if line.startswith("| <code>")], [
            f"| <code>baseline hold</code> | <code>{FIRST}</code> | 1 | <code>{ALERT}</code> | 420s | Still failing |",
            f"| <code>20m hold</code> | <code>{LATER}</code> | 1 | <code>{ALERT}</code> | 600s | Newly failed |",
        ])

    def test_native_error_in_later_candidate_publishes_no_partial_report(self):
        broken = self.outputs / "broken alert rule.yml"
        broken.write_text("groups: [\n", encoding="utf-8")
        result = self.compare_candidates("--candidate", "first", "after.rules.yml", "--candidate", "broken rollout", broken)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("broken rollout", result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(list(self.outputs.iterdir()), [broken])

    def test_occupied_junit_output_preserves_existing_file_and_does_not_publish_json(self):
        self.junit.write_bytes(b"existing CI artifact\n")
        result = self.compare_candidates("--candidate", "fast", "after.rules.yml", "--candidate", "slow", BASELINE)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(list(self.outputs.iterdir()), [self.junit])
        self.assertEqual(self.junit.read_bytes(), b"existing CI artifact\n")

    def test_repeated_candidate_rejects_alias_of_rule_already_in_that_set(self):
        alias = self.outputs / "alternative path.yml"
        alias.symlink_to(self.demo / "after.rules.yml")
        result = self.compare_candidates("--candidate", "trial", "after.rules.yml", "--candidate", "another", BASELINE,
                                         "--candidate", "trial", alias)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("duplicate", result.stderr.lower())
        self.assertIn("trial", result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(list(self.outputs.iterdir()), [alias])


if __name__ == "__main__":
    unittest.main()
