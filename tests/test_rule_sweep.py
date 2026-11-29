import copy
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from rule_sweep import expand_keep_firing_for, keep_firing_for_ms, prepare_timing_sweep


HAS_YAML = importlib.util.find_spec("yaml") is not None
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))
TARGET = "QueuePressure"
DEPENDENCIES = b"""# Keep comments and original bytes in independent files.
groups:
- name: recording
  interval: 10s
  rules:
  - record: active_queue
    expr: sum(queue_depth)
  - record: QueuePressure
    expr: vector(0)
"""
ALERTS = b"""groups:
- name: notifications
  interval: 10s
  limit: 20
  rules:
  - &base
    alert: QueuePressureBase
    expr: |-
      active_queue > 0
    keep_firing_for: &original_hold 20s
    labels:
      source: 'on'
      shard: '0007'
  - &selected
    <<: *base
    alert: QueuePressure
  - <<: *selected
    alert: QueuePressureShadow
  - <<: *base
    alert: queuepressure
    keep_firing_for: *original_hold
"""
SCALARS = b"""groups:
- name: lex
  limit: 3
  rules:
  - alert: LexicalRule
    expr: 0x10
    labels:
      token: on
      shard: 0017
      date: 2025-01-02
      clock: 1:30
      ON: uppercase
      yes: affirmative
    annotations:
      note: NO
"""


@unittest.skipUnless(HAS_YAML, "PyYAML is required for rule sweeps")
class RuleSweepTests(unittest.TestCase):
    def test_prepare_validates_both_axes_and_all_rule_files_without_dumping_yaml(self):
        import yaml

        with patch.object(yaml, "dump", wraps=yaml.dump) as dump:
            prepare_timing_sweep([DEPENDENCIES, ALERTS], TARGET, ["10s"], ["20s"])
            for documents, pending, keep, message in (
                ([ALERTS], ["1m", "60s"], ["20s"], "duplicate for duration"),
                ([ALERTS], ["10s"], ["1m", "60s"], "duplicate keep_firing_for duration"),
                ([ALERTS, b"groups: ["], ["10s"], ["20s"], "could not read native Prometheus YAML"),
                ([ALERTS, ALERTS], ["10s"], ["20s"], "matches more than one rule"),
                ([DEPENDENCIES], ["10s"], ["20s"], "was not found"),
            ):
                with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                    prepare_timing_sweep(documents, TARGET, pending, keep)
            dump.assert_not_called()

    def test_two_axes_dump_one_candidate_per_request_and_detach_both_inherited_fields(self):
        import yaml

        alerts = ALERTS.replace(
            b"    keep_firing_for: &original_hold", b"    for: 10s\n    keep_firing_for: &original_hold",
        )
        original = yaml.safe_load(alerts)
        with patch.object(yaml, "dump", wraps=yaml.dump) as dump:
            variants = iter(prepare_timing_sweep([DEPENDENCIES, alerts], TARGET, ["0", "30s"], ["5s", "15s"]))
            pairs = [("0", "5s"), ("0", "15s"), ("30s", "5s"), ("30s", "15s")]
            for count, (pending, hold) in enumerate(pairs, 1):
                params, (dependency, candidate) = next(variants)
                self.assertEqual(dump.call_count, count)
                self.assertEqual(params, {"for": pending, "keep_firing_for": hold})
                self.assertEqual(dependency, DEPENDENCIES)
                expected = copy.deepcopy(original)
                expected["groups"][0]["rules"][1].update(params)
                self.assertEqual(yaml.safe_load(candidate), expected)
            with self.assertRaises(StopIteration):
                next(variants)
            self.assertEqual(dump.call_count, len(pairs))

    def test_exact_alert_replacement_detaches_merges_and_leaves_other_files_untouched(self):
        import yaml

        documents = [DEPENDENCIES, ALERTS, SCALARS]
        durations = ["1m", "0s", "2500ms", "9223372036854ms"]
        variants = expand_keep_firing_for(documents, TARGET, durations)
        self.assertEqual(list(variants), durations)
        original = yaml.safe_load(ALERTS)
        for duration, generated in variants.items():
            with self.subTest(duration=duration):
                dependency, changed, unrelated = generated
                self.assertEqual((dependency, unrelated), (DEPENDENCIES, SCALARS))
                expected = copy.deepcopy(original)
                expected["groups"][0]["rules"][1]["keep_firing_for"] = duration
                self.assertEqual(yaml.safe_load(changed), expected)
        self.assertEqual(documents, [DEPENDENCIES, ALERTS, SCALARS])

    def check_with_promtool(self, documents, cases, *, series=(), group_order=()):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = []
            for number, document in enumerate(documents):
                path = root / f"rules-{number}.yml"
                path.write_bytes(document)
                paths.append(path.name)
            fixture = {"rule_files": paths, "evaluation_interval": "10s", "group_eval_order": list(group_order),
                       "tests": [{"interval": "10s", "input_series": list(series), "alert_rule_test": cases}]}
            (root / "checks.yml").write_text(json.dumps(fixture), encoding="utf-8")
            run = subprocess.run([PROMTOOL, "test", "rules", "checks.yml"], cwd=root, text=True, capture_output=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    @unittest.skipUnless(PROMTOOL, "promtool unavailable; set PROMTOOL to its path")
    def test_native_replay_changes_only_the_selected_rule_recovery(self):
        documents = [DEPENDENCIES, ALERTS]
        variants = expand_keep_firing_for(documents, TARGET, ["0s", "40s"])
        labels = [{"exp_labels": {"source": "on", "shard": "0007"}}]
        for rules, target_at_30s, target_at_50s in ((documents, labels, []), (variants["0s"], [], []),
                                                   (variants["40s"], labels, labels)):
            cases = []
            for name in ("QueuePressureBase", TARGET, "QueuePressureShadow", "queuepressure"):
                cases.extend([
                    {"alertname": name, "eval_time": "10s", "exp_alerts": labels},
                    {"alertname": name, "eval_time": "30s", "exp_alerts": target_at_30s if name == TARGET else labels},
                    {"alertname": name, "eval_time": "50s", "exp_alerts": target_at_50s if name == TARGET else []},
                ])
            self.check_with_promtool(rules, cases, series=[{"series": "queue_depth", "values": "0 1 0 0 0 0 0"}],
                                     group_order=("recording", "notifications"))

    def test_adding_hold_preserves_lexical_scalars_and_numeric_group_limit(self):
        import yaml

        generated, = expand_keep_firing_for([SCALARS], "LexicalRule", ["0s"])["0s"]
        original = yaml.load(SCALARS, Loader=yaml.BaseLoader)
        expected = copy.deepcopy(original)
        expected["groups"][0]["rules"][0]["keep_firing_for"] = "0s"
        self.assertEqual(yaml.load(generated, Loader=yaml.BaseLoader), expected)
        group, = yaml.safe_load(generated)["groups"]
        self.assertIs(type(group["limit"]), int)
        self.assertEqual(group["limit"], 3)

    @unittest.skipUnless(PROMTOOL, "promtool unavailable; set PROMTOOL to its path")
    def test_promtool_retains_yaml_scalar_spelling_in_runtime_alert_labels(self):
        generated = expand_keep_firing_for([SCALARS], "LexicalRule", ["1s"])["1s"]
        cases = [{"alertname": "LexicalRule", "eval_time": "10s", "exp_alerts": [{
            "exp_labels": {"token": "on", "shard": "0017", "date": "2025-01-02", "clock": "1:30",
                           "ON": "uppercase", "yes": "affirmative"},
            "exp_annotations": {"note": "NO"},
        }]}]
        for docs in ([SCALARS], generated):
            self.check_with_promtool(docs, cases)

    def test_alert_must_have_one_effective_occurrence_and_keys_must_be_unambiguous(self):
        duplicate_expr = b"groups: [{name: g, rules: [{alert: QueuePressure, expr: vector(1), expr: vector(0)}]}]"
        repeated_alias = b"groups: [{name: g, rules: [&rule {alert: QueuePressure, expr: vector(1)}, *rule]}]"
        for label, documents, name in (
            ("absent", [DEPENDENCIES, SCALARS], TARGET),
            ("case-sensitive", [ALERTS], "QUEUEPRESSURE"),
            ("multiple files", [ALERTS, ALERTS], TARGET),
            ("same alias twice", [repeated_alias], TARGET),
            ("duplicate key", [duplicate_expr], TARGET),
        ):
            with self.subTest(label=label), self.assertRaises(ValueError):
                expand_keep_firing_for(documents, name, ["0s"])

    def test_rejects_invalid_or_semantically_duplicate_durations(self):
        for durations in ([], ["60s", "1m"], ["0s", "0ms"], ["0", "0s"], ["-1s"], ["1s1s"], ["1s1h"],
                          ["1.5s"], ["9223372036855ms"]):
            with self.subTest(durations=durations), self.assertRaises(ValueError):
                expand_keep_firing_for([ALERTS], TARGET, durations)

    def test_unitless_zero_preserves_the_requested_spelling(self):
        import yaml

        self.assertEqual(keep_firing_for_ms("0"), 0)
        generated = expand_keep_firing_for([ALERTS], TARGET, ["0"])
        self.assertEqual(list(generated), ["0"])
        self.assertEqual(yaml.safe_load(generated["0"][0])["groups"][0]["rules"][1]["keep_firing_for"], "0")

    def test_only_first_document_in_each_native_file_supplies_effective_alerts(self):
        import yaml

        dependency_with_ignored_target = DEPENDENCIES + b"\n---\n" + ALERTS
        target_with_invalid_trailer = ALERTS + b"\n---\ngroups: [\n"
        files = [dependency_with_ignored_target, target_with_invalid_trailer]
        dependency, changed = expand_keep_firing_for(files, TARGET, ["15s"])["15s"]
        self.assertEqual(dependency, dependency_with_ignored_target)
        first = next(yaml.safe_load_all(changed))
        self.assertEqual(first["groups"][0]["rules"][1]["keep_firing_for"], "15s")
        with self.assertRaises(ValueError):
            expand_keep_firing_for([dependency_with_ignored_target], TARGET, ["15s"])


if __name__ == "__main__":
    unittest.main()
