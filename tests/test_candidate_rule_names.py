from html import unescape
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile

from candidate_archive import PassingRulesWriter


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "incident_to_promtool.py"
HAS_YAML = importlib.util.find_spec("yaml") is not None
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))


def group(name, *rules):
    return {"name": name, "rules": [{kind: rule, "expr": "vector(1)"} for kind, rule in rules]}


def document(*groups):
    return (json.dumps({"groups": list(groups)}, ensure_ascii=False) + "\n").encode()


def resource(name, native):
    return {"apiVersion": "monitoring.coreos.com/v1", "kind": "PrometheusRule",
            "metadata": {"name": name}, "spec": json.loads(native)}


class CandidateRuleNamesTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.archive = self.root / "verified.zip"

    def write_archive(self, baseline, candidate):
        with ZipFile(self.archive, "w") as archive:
            writer = PassingRulesWriter(archive)
            writer.add_baseline(baseline)
            writer.add("tuned", candidate)
            writer.finish("strict")

    def write(self, name, data):
        path = self.root / name
        path.write_bytes(data)
        return path

    def cli(self, *args, status=0, no_site=False):
        interpreter = [sys.executable, "-S"] if no_site else [sys.executable]
        run = subprocess.run([*interpreter, CLI, *args], cwd=self.root, capture_output=True, timeout=30,
                             env={**os.environ, "PATH": "", "PYTHONPATH": "", "PROMTOOL": ""})
        self.assertEqual(run.returncode, status, run.stderr.decode(errors="replace"))
        if status == 2:
            self.assertEqual(run.stdout, b"")
            self.assertTrue(run.stderr)
        return run

    def check(self, paths, *options, status=0, fmt="json", no_site=False):
        against = [arg for path in paths for arg in ("--against", path)]
        return self.cli("export-candidate", self.archive, "--check-current", *against, f"--format={fmt}",
                        *options, status=status, no_site=no_site)

    def assert_names(self, report, reference, changes):
        self.assertEqual(report["rule_names"], {"reference": reference, "changes": [
            {"kind": kind, "name": name, "reference_count": old, "current_count": new}
            for kind, name, old, new in changes
        ]})

    @unittest.skipUnless(HAS_YAML, "rule name comparison requires PyYAML")
    def test_removing_middle_file_counts_only_missing_definitions_across_all_groups_and_slots(self):
        first = document(group("one", ("record", "Shared")), group("two", ("alert", "Repeat")))
        middle = document(group("lost", ("record", "lost_metric"), ("alert", "Shared"), ("alert", "Repeat")))
        last = document(group("last", ("alert", "LastSurvives"), ("record", "last_metric")))
        archived = [first, middle, last]
        self.write_archive(archived, archived)
        paths = [self.write("first.yml", first), self.write("last.yml", last)]
        plain = json.loads(self.check(paths, status=1, no_site=True).stdout)
        measured = json.loads(self.check(paths, "--compare-rule-names", "candidate", status=1).stdout)
        self.assertEqual(measured["status"], "drifted")
        self.assertEqual({k: v for k, v in measured.items() if k != "rule_names"}, plain)
        self.assertNotIn("rule_names", plain)
        self.assert_names(measured, "candidate", [
            ("alert", "Repeat", 2, 1), ("alert", "Shared", 1, 0), ("record", "lost_metric", 1, 0),
        ])
        reordered = [paths[1], self.write("middle.yml", middle), paths[0]]
        report = json.loads(self.check(reordered, "--compare-rule-names=baseline", status=1).stdout)
        self.assertEqual(report["status"], "drifted")
        self.assert_names(report, "baseline", [])

    @unittest.skipUnless(PROMTOOL and HAS_YAML, "needs real promtool and PyYAML")
    def test_name_reference_is_independent_of_byte_gate_on_a_real_passing_archive(self):
        demo = ROOT / "demo"
        base = [demo / "before.rules.yml", self.write("baseline-extra.yml",
                document(group("aux", ("record", "prior_signal"), ("alert", "Legacy"))))]
        winner = [demo / "after.rules.yml", self.write("winner-extra.yml",
                  document(group("aux", ("record", "next_signal"), ("alert", "Replacement"))))]
        self.cli(demo / "demo.json", "--matrix", demo / "incident.matrix.json", "--output", "payment.test.yml")
        self.cli("compare-candidates", "payment.test.yml", "--before", base[0], "--before", base[1],
                 "--candidate", "tuned", winner[0], "--candidate", "tuned", winner[1],
                 "--include-baseline", "--export-passing", self.archive, "--promtool", PROMTOOL)

        report = json.loads(self.check(winner, "--expect=candidate", "--compare-rule-names=baseline").stdout)
        self.assertEqual((report["status"], report["expectation"], report["passed"]), ("candidate", "candidate", True))
        self.assert_names(report, "baseline", [
            ("alert", "Legacy", 1, 0), ("alert", "Replacement", 0, 1),
            ("record", "next_signal", 0, 1), ("record", "prior_signal", 1, 0),
        ])
        same = json.loads(self.check(winner, "--expect=baseline", "--compare-rule-names=candidate", status=1).stdout)
        self.assertEqual((same["status"], same["passed"]), ("candidate", False))
        self.assert_names(same, "candidate", [])
        modified = self.write("three-minute-alert.yml", winner[0].read_bytes().replace(b"for: 2m", b"for: 3m"))
        drift = json.loads(self.check([modified, winner[1]], "--compare-rule-names=candidate", status=1).stdout)
        self.assertEqual(drift["status"], "drifted")
        self.assert_names(drift, "candidate", [])

    @unittest.skipUnless(HAS_YAML, "Kubernetes manifests require PyYAML")
    def test_kubernetes_combines_all_resources_and_reports_the_wholly_missing_inventory(self):
        native = [
            document(group("alerts", ("alert", "Repeated"), ("alert", "OnlyAlert"))),
            document(group("metrics", ("record", "OnlyAlert"), ("alert", "Repeated"))),
        ]
        manifest = self.root / "deployed.yaml"
        items = [resource("one", native[0]), resource("two", native[1])]
        wrapper = {"apiVersion": "v1", "kind": "List", "items": items}
        manifest.write_text(json.dumps(wrapper), encoding="utf-8")
        converted = self.root / "converted"
        self.cli("export-rules", manifest, "--output-dir", converted)
        rules = [(converted / f"rules-{i}.yml").read_bytes() for i in (1, 2)]
        self.write_archive(rules, rules)
        options = ["--rule-format=kubernetes", "--compare-rule-names=candidate"]
        complete = json.loads(self.check([manifest], *options).stdout)
        self.assertEqual(complete["status"], "unchanged")
        self.assert_names(complete, "candidate", [])

        wrapper["items"] = [resource("four", document(group("renamed", ("alert", "Added"), ("alert", "Repeated"))))]
        manifest.write_text(json.dumps(wrapper), encoding="utf-8")
        subset = json.loads(self.check([manifest], *options, status=1).stdout)
        self.assert_names(subset, "candidate", [
            ("alert", "Added", 0, 1), ("alert", "OnlyAlert", 1, 0), ("alert", "Repeated", 2, 1),
            ("record", "OnlyAlert", 1, 0),
        ])
        wrapper["items"] = []
        manifest.write_text(json.dumps(wrapper), encoding="utf-8")
        absent = json.loads(self.check([manifest], *options, status=1).stdout)
        self.assertEqual(absent["manifests_without_rules"], [str(manifest)])
        self.assert_names(absent, "candidate", [
            ("alert", "OnlyAlert", 1, 0), ("alert", "Repeated", 2, 0), ("record", "OnlyAlert", 1, 0),
        ])

    @unittest.skipUnless(HAS_YAML, "rule name comparison requires PyYAML")
    def test_duplicate_slots_and_markdown_describe_increased_and_reduced_multiplicities(self):
        first = document(group("probe", ("record", "count_one"), ("alert", "Repeated")))
        last = document(group("last", ("record", "count_one"), ("record", "doubled")))
        self.write_archive([first, first, last], [first, first, last])
        paths = [self.write("first", first), self.write("last", last)]
        live = [paths[0], paths[1], paths[1]]
        options = ["--compare-rule-names=candidate"]
        report = json.loads(self.check(live, *options, status=1).stdout)
        self.assert_names(report, "candidate", [("alert", "Repeated", 2, 1), ("record", "doubled", 1, 2)])
        markdown = unescape(self.check(live, *options, fmt="markdown", status=1).stdout.decode())
        for label in ("candidate", "Repeated", "doubled"):
            self.assertIn(label, markdown)
        self.assertNotIn("count_one", markdown)

    @unittest.skipUnless(PROMTOOL and HAS_YAML, "needs real promtool and PyYAML")
    def test_explicit_yaml_scalar_tags_keep_the_alert_names_observed_by_promtool(self):
        tagged = ["!!bool true", "!!binary b24=", "!!float 1.0", "!!int 0017"]
        rules = ("groups:\n- name: lexical\n  rules:\n" +
                 "".join(f"  - alert: {label}\n    expr: vector(1)\n" for label in tagged)).encode()
        path = self.write("tagged.yml", rules)
        names = ["0017", "1.0", "on", "true"]
        fixture = self.write("lexical.test.yml", json.dumps({
            "rule_files": [path.name], "evaluation_interval": "1m",
            "tests": [{"alert_rule_test": [{"eval_time": "0s", "alertname": name, "exp_alerts": [{}]}
                                           for name in names]}],
        }).encode())
        checked = subprocess.run([PROMTOOL, "test", "rules", fixture], cwd=self.root, capture_output=True, timeout=30)
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        empty = document()
        self.write_archive([empty], [rules])
        current = self.write("empty-native.yml", empty)
        missing = json.loads(self.check([current], "--expect=baseline", "--compare-rule-names=candidate").stdout)
        self.assert_names(missing, "candidate", [("alert", name, 1, 0) for name in names])

    @unittest.skipUnless(HAS_YAML, "rule name comparison requires PyYAML")
    def test_only_selected_reference_and_current_files_are_parsed_and_bad_late_files_emit_nothing(self):
        good = document(group("valid", ("alert", "Healthy")))
        bad = b"groups: [\n"
        self.write_archive([good, bad], [good, good])
        one = self.write("known.yaml", good)
        self.assert_names(json.loads(self.check([one, one], "--compare-rule-names=candidate").stdout), "candidate", [])
        self.check([one, one], "--compare-rule-names=baseline", status=2)
        for contents in (bad, b"groups: [{name: x, rules: [{expr: up}]}]",
                         b"groups: [{name: x, rules: [{alert: One, record: Two, expr: up}]}]"):
            with self.subTest(contents=contents):
                late = self.write("malformed-final.yaml", contents)
                plain = json.loads(self.check([one, late], "--expect=candidate", status=1).stdout)
                self.assertNotIn("rule_names", plain)
                error = self.check([one, late], "--compare-rule-names=candidate", status=2)
                self.assertIn(late.name.encode(), error.stderr)

    def test_default_native_check_remains_dependency_free_and_explicit_comparison_requires_the_parser(self):
        good = document(group("native", ("alert", "Healthy")))
        self.write_archive([good], [good])
        path = self.write("native.yaml", good)
        plain = json.loads(self.check([path], no_site=True).stdout)
        self.assertEqual(plain["status"], "unchanged")
        self.assertNotIn("rule_names", plain)
        error = self.check([path], "--compare-rule-names=baseline", status=2, no_site=True)
        self.assertIn(b"PyYAML", error.stderr)
        self.check([path], "--compare-rule-names=either", status=2)
        self.cli("export-candidate", self.archive, "--diff", "--compare-rule-names=candidate", status=2)
