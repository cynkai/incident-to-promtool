import importlib.util
from html import unescape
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


def rules(group, *entries):
    return json.dumps({"groups": [{"name": group, "rules": entries}]}).encode()


class CandidateRuleFieldsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.archive = self.root / "passing.zip"

    def archive_rules(self, baseline, candidate):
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
        result = subprocess.run([*interpreter, CLI, *args], cwd=self.root, capture_output=True, timeout=30,
                                env={**os.environ, "PATH": "", "PYTHONPATH": "", "PROMTOOL": ""})
        self.assertEqual(result.returncode, status, result.stderr.decode(errors="replace"))
        if status == 2:
            self.assertEqual(result.stdout, b"")
            self.assertTrue(result.stderr)
        return result

    def check(self, paths, *options, status=0, no_site=False, fmt="json"):
        against = [arg for path in paths for arg in ("--against", path)]
        return self.cli("export-candidate", self.archive, "--check-current", *against, f"--format={fmt}",
                        *options, status=status, no_site=no_site)

    def assert_fields(self, report, reference, changes=(), unpaired=()):
        self.assertEqual(report["rule_fields"], {
            "reference": reference,
            "changes": [
                {"group": group, "kind": kind, "name": name, "field": field,
                 "reference_value": old, "current_value": new} for group, kind, name, field, old, new in changes
            ],
            "unpaired": [
                {"group": group, "kind": kind, "name": name, "reference_count": old, "current_count": new}
                for group, kind, name, old, new in unpaired
            ],
        })

    @unittest.skipUnless(PROMTOOL and HAS_YAML, "needs real promtool and PyYAML")
    def test_field_reference_is_independent_of_name_reference_and_byte_gate_for_a_real_winner(self):
        demo = ROOT / "demo"
        base_extra = self.write("baseline-extra.yml", rules("aux", {"record": "old_metric", "expr": "vector(1)"}))
        new_extra = self.write("winner-extra.yml", rules("aux", {"record": "new_metric", "expr": "vector(1)"}))
        contents = (demo / "after.rules.yml").read_bytes().replace(
            b"for: 2m\n", b"for: 2m\n        keep_firing_for: 1m\n",
        )
        tuned = self.write("tuned.yml", contents)
        self.cli(demo / "demo.json", "--matrix", demo / "incident.matrix.json", "--output", "payment.test.yml")
        self.cli("compare-candidates", "payment.test.yml", "--before", demo / "before.rules.yml", "--before", base_extra,
                 "--candidate", "tuned", tuned, "--candidate", "tuned", new_extra, "--include-baseline",
                 "--export-passing", self.archive, "--promtool", PROMTOOL)
        winner = [tuned, new_extra]
        options = ["--expect=candidate", "--compare-rule-names=candidate"]
        plain = json.loads(self.check(winner, *options).stdout)
        report = json.loads(self.check(winner, *options, "--compare-rule-fields=baseline").stdout)
        self.assertEqual({k: v for k, v in report.items() if k != "rule_fields"}, plain)
        self.assertNotIn("rule_fields", plain)
        self.assertEqual((report["status"], report["passed"]), ("candidate", True))
        self.assertEqual(report["rule_names"], {"reference": "candidate", "changes": []})
        self.assert_fields(report, "baseline", [
            ("payment", "alert", "PaymentErrorsHigh", "for", "6m", "2m"),
            ("payment", "alert", "PaymentErrorsHigh", "keep_firing_for", None, "1m"),
        ], [("aux", "record", "new_metric", 0, 1), ("aux", "record", "old_metric", 1, 0)])
        other = json.loads(self.check(winner, "--expect=baseline", "--compare-rule-fields=candidate",
                                      "--compare-rule-names=baseline", status=1).stdout)
        self.assertEqual((other["status"], other["passed"]), ("candidate", False))
        self.assertEqual([r["name"] for r in other["rule_names"]["changes"]], ["new_metric", "old_metric"])
        self.assert_fields(other, "candidate")

    @unittest.skipUnless(HAS_YAML, "field comparison requires PyYAML")
    def test_matching_crosses_file_order_but_distinguishes_group_kind_and_exact_field_text(self):
        alpha = rules("alpha", {"record": "Shared", "expr": "max(up)"}, {"alert": "Shared", "expr": "up", "for": "1m"})
        zeta = rules("zeta", {"alert": "Shared", "expr": "down", "keep_firing_for": "7m"})
        self.archive_rules([alpha, zeta], [alpha, zeta])
        paths = [self.write("z.yml", zeta), self.write("a.yml", alpha)]
        unchanged = json.loads(self.check(paths, "--compare-rule-fields=candidate", status=1).stdout)
        self.assertEqual(unchanged["status"], "drifted")
        self.assert_fields(unchanged, "candidate")
        paths[0].write_bytes(rules("zeta", {"alert": "Shared", "expr": "down", "keep_firing_for": "3m"}))
        paths[1].write_bytes(rules("alpha", {"alert": "Shared", "expr": "sum(up)", "for": "60s",
                                             "keep_firing_for": "4m"}, {"record": "Shared", "expr": "min(up)"}))
        report = json.loads(self.check(paths, "--compare-rule-fields=candidate", status=1).stdout)
        self.assert_fields(report, "candidate", [
            ("alpha", "alert", "Shared", "expr", "up", "sum(up)"), ("alpha", "alert", "Shared", "for", "1m", "60s"),
            ("alpha", "alert", "Shared", "keep_firing_for", None, "4m"),
            ("alpha", "record", "Shared", "expr", "max(up)", "min(up)"),
            ("zeta", "alert", "Shared", "keep_firing_for", "7m", "3m"),
        ])

    @unittest.skipUnless(HAS_YAML, "field comparison requires PyYAML")
    def test_missing_and_ambiguous_keys_are_unpaired_even_with_equal_duplicate_counts(self):
        first = rules("a", {"alert": "Clone", "expr": "up"}, {"alert": "Twin", "expr": "up"},
                      {"record": "decreased", "expr": "up"}, {"record": "gone", "expr": "vector(0)"})
        second = rules("a", {"record": "decreased", "expr": "up"}, {"alert": "Twin", "expr": "down"})
        self.archive_rules([first, second], [first, second])
        # Even byte-identical inventory has no unique pairing for these two keys.
        paths = [self.write("a.yml", first), self.write("b.yml", second)]
        exact = json.loads(self.check(paths, "--compare-rule-fields=candidate").stdout)
        self.assert_fields(exact, "candidate", unpaired=[
            ("a", "alert", "Twin", 2, 2), ("a", "record", "decreased", 2, 2),
        ])
        paths[0].write_bytes(rules("a", {"alert": "Twin", "expr": "new"}, {"alert": "Clone", "expr": "up"},
                                   {"record": "decreased", "expr": "changed"}))
        paths[1].write_bytes(rules("a", {"alert": "Twin", "expr": "newer"}, {"alert": "Clone", "expr": "other"},
                                   {"record": "added", "expr": "up"}))
        different = json.loads(self.check(paths, "--compare-rule-fields=candidate", status=1).stdout)
        self.assert_fields(different, "candidate", unpaired=[
            ("a", "alert", "Clone", 1, 2), ("a", "alert", "Twin", 2, 2), ("a", "record", "added", 0, 1),
            ("a", "record", "decreased", 2, 1), ("a", "record", "gone", 1, 0),
        ])

    @unittest.skipUnless(HAS_YAML, "field comparison requires PyYAML")
    def test_tagged_numeric_and_multiline_text_and_empty_vs_missing_values(self):
        archived = b"""groups:
- name: !!int 0017
  rules:
  - {alert: !!binary b24=, expr: !!int 0007, for: null, keep_firing_for: ''}
  - {alert: initially_empty, expr: null}
  - {alert: unset, expr: null, for: null}
  - {record: result, expr: !!float 1.0}
"""
        current = b"""groups:
- name: '0017'
  rules:
  - {record: result, expr: !!binary dmVjdG9yKDEp, for: [ignored], keep_firing_for: 5m}
  - {alert: unset}
  - {alert: initially_empty, expr: ''}
  - alert: 'on'
    expr: |-
      sum(rate(errors[5m]))
        > 1
    for: ''
"""
        self.archive_rules([archived], [archived])
        path = self.write("current.yml", current)
        result = json.loads(self.check([path], "--compare-rule-fields=baseline", status=1).stdout)
        self.assert_fields(result, "baseline", [
            ("0017", "alert", "initially_empty", "expr", None, ""),
            ("0017", "alert", "on", "expr", "0007", "sum(rate(errors[5m]))\n  > 1"),
            ("0017", "alert", "on", "for", None, ""), ("0017", "alert", "on", "keep_firing_for", "", None),
            ("0017", "record", "result", "expr", "1.0", "vector(1)"),
        ])
        markdown = unescape(self.check([path], "--compare-rule-fields=baseline", fmt="markdown", status=1).stdout.decode())
        for label in ("0017", "initially_empty", "keep_firing_for", "vector(1)", "Absent", "Empty string"):
            self.assertIn(label, markdown)

    @unittest.skipUnless(HAS_YAML, "Kubernetes manifests require PyYAML")
    def test_kubernetes_resource_reorder_and_absence_do_not_change_rule_identity(self):
        def manifest(groups):
            items = [{"apiVersion": "monitoring.coreos.com/v1", "kind": "PrometheusRule",
                      "metadata": {"name": name}, "spec": json.loads(rules(name, rule))} for name, rule in groups]
            return json.dumps({"apiVersion": "v1", "kind": "List", "items": items}).encode()

        alert = {"alert": "Queue", "expr": "up", "for": "1m"}
        record = {"record": "Queue", "expr": "up"}
        path = self.write("deployed.yml", manifest([("east", alert), ("west", record)]))
        native = self.root / "native"
        self.cli("export-rules", path, "--output-dir", native)
        verified = [(native / f"rules-{slot}.yml").read_bytes() for slot in (1, 2)]
        self.archive_rules(verified, verified)
        opts = ["--rule-format=kubernetes", "--compare-rule-fields=candidate"]
        path.write_bytes(manifest([("west", record), ("east", {**alert, "for": "15s"})]))
        partially_changed = json.loads(self.check([path], *opts, status=1).stdout)
        self.assert_fields(partially_changed, "candidate", [("east", "alert", "Queue", "for", "1m", "15s")])
        path.write_bytes(manifest([]))
        absent = json.loads(self.check([path], *opts, status=1).stdout)
        self.assert_fields(absent, "candidate", unpaired=[("east", "alert", "Queue", 1, 0),
                                                          ("west", "record", "Queue", 1, 0)])

    @unittest.skipUnless(HAS_YAML, "field comparison requires PyYAML")
    def test_field_validation_is_opt_in_preserves_name_only_checks_and_never_publishes_partial_json(self):
        good = rules("valid", {"alert": "Healthy", "expr": "up"})
        malformed_group = b"groups: [{rules: [{alert: Healthy, expr: up}]}]"
        self.archive_rules([good], [malformed_group])
        live = self.write("good.yml", good)
        run = self.check([live], "--expect=baseline", "--compare-rule-fields=baseline", "--compare-rule-names=candidate")
        report = json.loads(run.stdout)
        self.assert_fields(report, "baseline")
        self.assertEqual(report["rule_names"], {"reference": "candidate", "changes": []})
        self.check([live], "--compare-rule-fields=candidate", status=2)
        late = self.root / "broken-later.yml"
        for bad in (
            malformed_group, b"groups: [{name: a, rules: [{alert: Broken, expr: [up]}]}]",
            b"groups: [{name: a, rules: [{alert: Twice, for: [1m]}, {alert: Twice}]}]",
            b"groups: [{name: a, rules: [{alert: Broken, expr: !!binary /w==}]}]",
        ):
            with self.subTest(rule=bad):
                late.write_bytes(bad)
                failed = self.check([live, late], "--compare-rule-fields=baseline", status=2)
                self.assertIn(late.name.encode(), failed.stderr)

    def test_default_needs_no_parser_and_invalid_modes_emit_no_stdout(self):
        good = rules("simple", {"alert": "Healthy", "expr": "up"})
        self.archive_rules([good], [good])
        live = self.write("current.yml", good)
        report = json.loads(self.check([live], no_site=True).stdout)
        self.assertEqual(report["status"], "unchanged")
        self.assertNotIn("rule_fields", report)
        missing = self.check([live], "--compare-rule-fields=candidate", no_site=True, status=2)
        self.assertIn(b"PyYAML", missing.stderr)
        self.check([live], "--compare-rule-fields=either", status=2)
        self.cli("export-candidate", self.archive, "--diff", "--compare-rule-fields=baseline", status=2)
