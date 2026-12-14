import importlib.util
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


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "incident_to_promtool.py"
SAMPLES = ROOT / "demo" / "recovery"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))
ALERT = "PaymentQueueBacklog"
FIXTURE, CAPTURE, RULES = "queue.test.yml", "capture.json", "baseline.rules.yml"
CHECKS = [
    FIXTURE, "--capture-summary", CAPTURE, "--timeline-end", "12m",
    "--timeline-fire-by", "2m", "--timeline-resolve-by", "9m", "--timeline-max-refires", "0",
]


def cli(directory, *arguments):
    return subprocess.run([sys.executable, CLI, *arguments], cwd=directory, capture_output=True, text=True, timeout=30)


@unittest.skipUnless(PROMTOOL and importlib.util.find_spec("yaml"), "promtool and PyYAML are required for a sweep")
class CandidateSweepTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "capture"
        self.source.mkdir()
        shutil.copyfile(SAMPLES / RULES, self.source / RULES)
        capture = cli(self.source, SAMPLES / "flapping.incident.json", "--matrix", SAMPLES / "flapping.matrix.json",
                      "--output", FIXTURE, "--summary-format=json")
        self.assertEqual(capture.returncode, 0, capture.stderr)
        (self.source / CAPTURE).write_text(capture.stdout, encoding="utf-8")
        self.machine, self.junit = self.root / "review.json", self.root / "review.xml"
        self.log = self.root / "calls"

    def proxy(self, *, fail_at=None):
        executable = self.root / "counting promtool"
        calls = shlex.quote(str(self.log))
        script = f'#!/bin/sh\nprintf "%s\\n" "$3" >> {calls}\n'
        if fail_at is not None:
            script += f'if [ "$(wc -l < {calls})" -eq {fail_at} ]; then echo "test engine failure" >&2; exit 2; fi\n'
        executable.write_text(script + f'exec {shlex.quote(PROMTOOL)} "$@"\n', encoding="utf-8")
        executable.chmod(0o755)
        return executable

    def compare(self, options, *, directory=None, rules=RULES, promtool=PROMTOOL):
        return cli(directory or self.source, "compare-candidates", *CHECKS, "--before", rules, *options,
                   "--promtool", promtool, "--json-report", self.machine, "--junit-report", self.junit)

    def capture_spike(self):
        capture = cli(self.source, SAMPLES / "spike.incident.json", "--matrix", SAMPLES / "spike.matrix.json",
                      "--output", "spike.yml")
        self.assertEqual(capture.returncode, 0, capture.stderr)

    def test_coverage_filters_passing_archive_and_rechecks_the_archived_rules(self):
        self.capture_spike()
        (self.source / "removed.yml").write_text("groups: []\n", encoding="utf-8")
        (self.source / "extra.yml").write_text(
            "groups:\n- name: other\n  rules:\n  - alert: Unchecked\n    expr: queue > 0\n", encoding="utf-8",
        )
        args = ["spike.yml", "--before", RULES, "--promtool", PROMTOOL, "--include-evidence"]
        result = cli(self.source, "compare-candidates", *args, "--candidate", "removed", "removed.yml",
                     "--candidate", "extra", RULES, "--candidate", "extra", "extra.yml", "--candidate", "kept", RULES,
                     "--alert-coverage", "all", "--export-passing", "passing.zip",
                     "--json-report", self.machine, "--junit-report", self.junit)
        self.assertEqual(result.returncode, 1, result.stderr)
        candidates = json.loads(self.machine.read_bytes())["candidates"]
        self.assertTrue(all(row["comparison"]["gate"]["passed"] for row in candidates))
        self.assertEqual([row["passed"] for row in candidates], [False, False, True])
        self.assertIn("| Failed (0/1) | Failed |", result.stdout)
        self.assertIn("| Failed (1/2) | Failed |", result.stdout)
        self.assertIn("| Passed (1/1) | Passed |", result.stdout)
        self.assertIn(f"<code>removed</code> | <code>{ALERT}</code> | 0 | 3 | 0 | Missing alert rule |", result.stdout)
        self.assertIn("| <code>extra</code> | <code>Unchecked</code> | 1 | 0 | 0 | No checkpoints |", result.stdout)
        failures = ElementTree.parse(self.junit).findall(".//testcase[failure]")
        self.assertEqual([case.find("failure").get("type") for case in failures], ["missing_rule", "untested"])

        replay = cli(self.source, "compare-candidates", FIXTURE, *args, "--from-passing", "passing.zip",
                     "--alert-coverage", "positive", "--export-passing", "replay.zip", "--json-report", "replay.json")
        self.assertEqual(replay.returncode, 0, replay.stderr)
        kept, = json.loads((self.source / "replay.json").read_bytes())["candidates"]
        self.assertEqual(kept["name"], "kept")
        check, = kept["comparison"]["alert_coverage"]["checks"]
        self.assertEqual(check["fixtures"], [FIXTURE, "spike.yml"])
        evidence = cli(self.source, "export-candidate", "replay.zip", "--explain", "--format=json")
        self.assertEqual(evidence.returncode, 0, evidence.stderr)
        self.assertEqual(json.loads(evidence.stdout), kept["comparison"])
        review = cli(self.source, "export-candidate", "replay.zip", "--explain", "--also-passed", "passing.zip")
        self.assertEqual(review.returncode, 0, review.stderr)
        self.assertIn(f"| 1 | <code>all</code> | <code>{ALERT}</code> | 1 | 3 | 0 |", review.stdout)
        self.assertIn(f"| 2 | <code>positive</code> | <code>{ALERT}</code> | 1 | 6 | 1 |", review.stdout)

    def test_quiet_only_checkpoints_block_positive_coverage_for_every_sweep_value(self):
        self.capture_spike()
        args = ["spike.yml", "--before", RULES, "--promtool", PROMTOOL,
                "--vary-alert", ALERT, "--for", "1m", "--for", "2m"]
        ordinary = cli(self.source, "compare-candidates", *args, "--json-report", "ordinary.json")
        self.assertEqual(ordinary.returncode, 0, ordinary.stderr)
        self.assertNotIn("Alert coverage", ordinary.stdout)
        report = json.loads((self.source / "ordinary.json").read_bytes())
        self.assertEqual(report["sweep"]["passing_values"], ["1m", "2m"])
        self.assertTrue(all("alert_coverage" not in row["comparison"] for row in report["candidates"]))
        result = cli(self.source, "compare-candidates", *args, "--alert-coverage", "positive",
                     "--json-report", self.machine, "--junit-report", self.junit)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(json.loads(self.machine.read_bytes())["sweep"]["passing_values"], [])
        self.assertEqual(result.stdout.count("No positive checkpoint"), 2)
        failures = ElementTree.parse(self.junit).findall(".//testcase[failure]")
        self.assertEqual(len(failures), 2)
        for case, value in zip(failures, ("1m", "2m")):
            self.assertIn(f"for={value}", case.get("classname"))
            self.assertEqual(case.find("failure").get("type"), "no_positive")

    def test_label_filter_uses_the_swept_alert_for_observations_and_blockers(self):
        result = self.compare(["--vary-alert", ALERT, "--keep-firing-for", "0s", "--keep-firing-for", "1m",
                               "--timeline-match-label", "queue=payments"])
        self.assertEqual(result.returncode, 1, result.stderr)
        report = json.loads(self.machine.read_bytes())
        self.assertEqual(report["sweep"]["passing_values"], ["1m"])
        for candidate in report["candidates"]:
            self.assertEqual(candidate["comparison"]["timeline"]["match_labels"], {"queue": "payments"})
        # Both candidates have observations, but only the 0s hold has a blocker.
        self.assertEqual(result.stdout.count(ALERT + '{queue="payments"}'), 3)

    def test_quiet_window_blocks_only_the_early_sweep_value_and_survives_export(self):
        args = [FIXTURE, "--before", RULES, "--promtool", PROMTOOL, "--timeline-end", "12m",
                "--timeline-quiet-through", "1m", "--timeline-fire-by", "2m",
                "--timeline-match-label", "queue=payments", "--include-evidence"]
        result = cli(self.source, "compare-candidates", *args, "--vary-alert", ALERT, "--for", "0s", "--for", "1m",
                     "--json-report", self.machine, "--junit-report", self.junit, "--export-passing", "passing.zip")
        self.assertEqual(result.returncode, 1, result.stderr)
        report = json.loads(self.machine.read_bytes())
        self.assertEqual(report["sweep"]["passing_values"], ["1m"])
        for row in report["candidates"]:
            self.assertEqual(row["comparison"]["summary"]["after"], {"matched": 3, "total": 3})
            self.assertTrue(row["comparison"]["timeline"]["deadline_gate"]["passed"])
        self.assertIn("| Quiet through 60s | First fired at 60s (1 firing tick) |", result.stdout)
        self.assertIn("Quiet through 60s — Stayed quiet", result.stdout)
        failure, = ElementTree.parse(self.junit).findall(".//testcase[failure]")
        self.assertIn("for=0s", failure.get("classname"))
        self.assertIn('queue="payments"', failure.get("name"))

        replay = cli(self.source, "compare-candidates", *args, "--timeline-alertname", ALERT,
                     "--from-passing", "passing.zip", "--export-passing", "replay.zip")
        self.assertEqual(replay.returncode, 0, replay.stderr)
        review = cli(self.source, "export-candidate", "replay.zip", "--explain", "--also-passed", "passing.zip")
        self.assertEqual(review.returncode, 0, review.stderr)
        self.assertEqual(review.stdout.count("quiet through 60s, first observed firing at 120s"), 2)

    def test_peak_instance_limit_filters_sweep_and_survives_scoped_policy_replay(self):
        sample = ROOT / "demo" / "fanout"
        shutil.copyfile(sample / "after.rules.yml", self.source / "after.rules.yml")
        # Allow a two-minute hold. Only the intervening fan-out distinguishes the candidates.
        incident = json.loads((sample / "demo.json").read_bytes())
        incident["expectations"] = [e for e in incident["expectations"] if e["at"] != "1m"]
        (self.source / "fanout.json").write_text(json.dumps(incident), encoding="utf-8")
        capture = cli(self.source, "fanout.json", "--matrix", sample / "incident.matrix.json", "--output", "pods.yml")
        self.assertEqual(capture.returncode, 0, capture.stderr)
        args = ["pods.yml", "--before", "after.rules.yml", "--promtool", PROMTOOL, "--include-evidence"]
        result = cli(self.source, "compare-candidates", *args, "--vary-alert", "QueueBacklog", "--for", "0s",
                     "--for", "2m", "--timeline-end", "5m", "--timeline-fire-by", "3m",
                     "--timeline-match-label", "service=checkout", "--timeline-max-firing-instances", "1",
                     "--json-report", self.machine, "--junit-report", self.junit, "--export-passing", "passing.zip")
        self.assertEqual(result.returncode, 1, result.stderr)
        report = json.loads(self.machine.read_bytes())
        self.assertEqual(report["sweep"]["passing_values"], ["2m"])
        for row in report["candidates"]:
            self.assertEqual(row["comparison"]["summary"]["after"], {"matched": 3, "total": 3})
            self.assertTrue(row["comparison"]["timeline"]["deadline_gate"]["passed"])
        self.assertIn("| Max firing instances 1 | First exceeded at 120s (2 firing). Peak 3 at 180s |", result.stdout)
        self.assertIn("| 3 at 180s → 1 at 180s |", result.stdout)
        failure, = ElementTree.parse(self.junit).findall(".//testcase[failure]")
        self.assertIn("for=0s", failure.get("classname"))
        self.assertEqual(json.loads(failure.findtext("failure"))["instance_gate"],
                         report["candidates"][0]["comparison"]["timeline"]["instance_gate"])

        scope = {"source": "pods.yml", "alertname": "QueueBacklog", "end": "5m"}
        checks = [
            {**scope, "match_labels": {"service": "checkout"}, "max_firing_instances": 1,
             "fire_by": "3m", "quiet_through": "2m", "resolve_by": "5m", "max_refires": 0},
            {**scope, "match_labels": {"pod": "worker-3"}, "max_firing_instances": 0},
            {**scope, "match_labels": {"pod": "worker-1"}, "fire_by": "3m"},
        ]
        policy = {"schema_version": 1, "checks": checks}
        (self.source / "pods.json").write_text(json.dumps(policy), encoding="utf-8")
        replay = cli(self.source, "compare-candidates", *args, "--timeline-policy", "pods.json",
                     "--from-passing", "passing.zip", "--export-passing", "replay.zip")
        self.assertEqual(replay.returncode, 0, replay.stderr)
        self.assertIn("| 1 at 180s → 0 | Max firing instances 0 — Passed |", replay.stdout)
        self.assertIn("| Not checked | Fire by 180s (Passed) |", replay.stdout)
        review = cli(self.source, "export-candidate", "replay.zip", "--explain", "--also-passed", "passing.zip")
        self.assertEqual(review.returncode, 0, review.stderr)
        self.assertEqual(review.stdout.count("peak firing instances 1 at 180s"), 2)
        self.assertIn("Max firing instances 0 | Group 1 — no firing observed, peak firing instances 0", review.stdout)

    def test_distinct_instances_filter_a_sweep_with_identical_peaks_and_survive_replay(self):
        fixture = json.loads((self.source / FIXTURE).read_bytes())
        # Two extra pods only fire in gaps between the usual pod's firings.
        series = fixture["tests"][0]["input_series"]
        series.extend([
            {"series": 'worker_queue_depth{queue="payments",pod="temporary-a"}',
             "values": "0 0 0 120 0 0 0 0 0 0 0 0 0"},
            {"series": 'worker_queue_depth{queue="payments",pod="temporary-b"}',
             "values": "0 0 0 0 0 0 0 120 0 0 0 0 0"},
        ])
        incident = self.source / "pods.yml"
        incident.write_text(json.dumps(fixture), encoding="utf-8")
        args = [incident.name, "--before", RULES, "--promtool", PROMTOOL, "--include-evidence"]
        result = cli(self.source, "compare-candidates", *args, "--vary-alert", ALERT, "--for", "0s", "--for", "1m",
                     "--timeline-end", "12m", "--timeline-match-label", "queue=payments",
                     "--timeline-max-firing-instances", "1", "--timeline-max-distinct-instances", "1",
                     "--json-report", self.machine, "--junit-report", self.junit, "--export-passing", "passing.zip")
        self.assertEqual(result.returncode, 1, result.stderr)
        report = json.loads(self.machine.read_bytes())
        self.assertEqual(report["sweep"]["passing_values"], ["1m"])
        for row in report["candidates"]:
            self.assertTrue(row["comparison"]["gate"]["passed"])
            self.assertTrue(row["comparison"]["timeline"]["instance_gate"]["passed"])
        self.assertIn("Max distinct instances 1 | First exceeded at 180s (2 distinct). Total 3", result.stdout)
        self.assertIn("| 1 → 3 (varying labels <code>pod</code>) |", result.stdout)
        self.assertNotIn("temporary-", result.stdout + self.machine.read_text() + self.junit.read_text())
        failure, = ElementTree.parse(self.junit).findall(".//testcase[failure]")
        self.assertIn("for=0s", failure.get("classname"))
        self.assertEqual(json.loads(failure.findtext("failure"))["distinct_instance_gate"],
                         report["candidates"][0]["comparison"]["timeline"]["distinct_instance_gate"])

        # A longer run of the second pod now survives a one-minute hold.
        series[-1]["values"] = "0 0 0 0 0 0 0 120 120 0 0 0 0"
        incident.write_text(json.dumps(fixture), encoding="utf-8")
        scope = {"source": incident.name, "alertname": ALERT, "end": "12m"}
        checks = [
            {**scope, "max_distinct_instances": 2},
            {**scope, "match_labels": {"pod": "temporary-a"}, "max_distinct_instances": 0},
            {**scope, "match_labels": {"queue": "payments"}, "fire_by": "2m"},
        ]
        policy = {"schema_version": 1, "checks": checks}
        (self.source / "pods.json").write_text(json.dumps(policy), encoding="utf-8")
        replay = cli(self.source, "compare-candidates", *args, "--timeline-policy", "pods.json",
                     "--from-passing", "passing.zip", "--export-passing", "replay.zip")
        self.assertEqual(replay.returncode, 0, replay.stderr)
        self.assertIn("| 0 → 0 | Max distinct instances 0 — Passed |", replay.stdout)
        self.assertIn("| Not checked | Fire by 120s (Passed) |", replay.stdout)
        review = cli(self.source, "export-candidate", "replay.zip", "--explain", "--also-passed", "passing.zip")
        self.assertEqual(review.returncode, 0, review.stderr)
        self.assertIn("distinct firing instances 1", review.stdout)
        self.assertIn("distinct firing instances 2 (varying labels <code>pod</code>)", review.stdout)
        self.assertNotIn("temporary-b", review.stdout)

    def test_queue_sweep_matches_independent_rule_replays_without_changing_sources(self):
        values = ["0s", "1m", "2m", "4m"]
        options = ["--vary-alert", ALERT, *(arg for value in values for arg in ("--keep-firing-for", value))]
        original = {path.name: path.read_bytes() for path in self.source.iterdir()}
        result = self.compare(options, promtool=self.proxy())
        self.assertEqual(result.returncode, 1, result.stderr)
        calls = [Path(arg.removeprefix("--junit=")).parent.name for arg in self.log.read_text().splitlines()]
        self.assertEqual(calls, ["before", "after", "after", "after", "after"])
        self.assertEqual({path.name: path.read_bytes() for path in self.source.iterdir()}, original)

        report = json.loads(self.machine.read_bytes())
        self.assertFalse(report["passed"])
        self.assertEqual(report["sweep"], {
            "field": "keep_firing_for", "alertname": ALERT, "passing_values": ["1m", "2m"],
        })
        self.assertEqual([row["name"] for row in report["candidates"]], values)
        self.assertEqual([row["parameter_value_ms"] for row in report["candidates"]], [0, 60_000, 120_000, 240_000])
        cases = ElementTree.parse(self.junit).findall(".//testcase")
        self.assertEqual((len(cases), sum(case.find("failure") is not None for case in cases)), (16, 2))
        observed = [(420_000, 1), (480_000, 0), (540_000, 0), (660_000, 0)]
        for row, (clears_at, refires) in zip(report["candidates"], observed, strict=True):
            with self.subTest(hold=row["name"]):
                self.assertEqual(row["rule_files"], [RULES])
                explicit_rules = self.root / "explicit.rules.yml"
                explicit_rules.write_bytes(original[RULES] + f"        keep_firing_for: {row['name']}\n".encode())
                review = self.root / f"{row['name']}.json"
                single = cli(self.source, "compare", *CHECKS, "--timeline-alertname", ALERT, "--before", RULES,
                             "--after", explicit_rules, "--promtool", PROMTOOL, "--json-report", review)
                self.assertEqual(single.returncode, int(not row["passed"]), single.stderr)
                comparison = row["comparison"]
                self.assertEqual(comparison, json.loads(review.read_bytes()))
                self.assertEqual(comparison["summary"]["after"], {"matched": 3, "total": 3})
                timeline = comparison["timeline"]
                self.assertEqual(timeline["resolution_gate"]["groups"][0]["after_resolved_offset_ms"], clears_at)
                group = timeline["refire_gate"]["groups"][0]
                self.assertEqual((group["after_refires"], group["first_excess_refire_offset_ms"]),
                                 (refires, 300_000 if refires else None))

    def test_hold_must_meet_the_policy_for_both_incidents(self):
        recovery = "short recovery.test.yml"
        capture = cli(self.source, SAMPLES / "incident.json", "--matrix", SAMPLES / "incident.matrix.json",
                      "--output", recovery)
        self.assertEqual(capture.returncode, 0, capture.stderr)
        policy = self.source / "timing policy.json"
        # Checks are intentionally ordered differently from the fixture arguments.
        policy.write_text(json.dumps({"schema_version": 1, "checks": [
            {"source": recovery, "alertname": ALERT, "end": "6m", "fire_by": "2m", "resolve_by": "4m"},
            {"source": FIXTURE, "alertname": ALERT, "end": "12m", "fire_by": "2m", "resolve_by": "9m", "max_refires": 0},
        ]}), encoding="utf-8")
        result = cli(self.source, "compare-candidates", FIXTURE, recovery, "--before", RULES,
                     "--vary-alert", ALERT, "--keep-firing-for", "1m", "--keep-firing-for", "2m",
                     "--timeline-policy", policy.name, "--promtool", self.proxy(), "--json-report", self.machine)
        self.assertEqual(result.returncode, 1, result.stderr)
        calls = [Path(arg.removeprefix("--junit=")).parent.name for arg in self.log.read_text().splitlines()]
        self.assertEqual(calls, ["before", "after", "after"])

        report = json.loads(self.machine.read_bytes())
        self.assertEqual(report["sweep"]["passing_values"], ["1m"])
        self.assertFalse(report["passed"])
        first, second = report["candidates"]
        self.assertEqual([(row["name"], row["passed"]) for row in (first, second)], [("1m", True), ("2m", False)])
        for row, clear_times in ((first, (240_000, 480_000)), (second, (300_000, 540_000))):
            comparison = row["comparison"]
            self.assertEqual(comparison["summary"]["after"], {"matched": 6, "total": 6})
            self.assertEqual([item["path"] for item in comparison["fixtures"]], [FIXTURE, recovery])
            checks = comparison["timeline_policy"]["checks"]
            self.assertEqual([check["fixture_path"] for check in checks], [recovery, FIXTURE])
            self.assertEqual([check["passed"] for check in checks], [row["passed"], True])
            for check, limit, cleared in zip(checks, (240_000, 540_000), clear_times, strict=True):
                gate = check["resolution_gate"]
                self.assertEqual((gate["resolve_by_ms"], gate["groups"][0]["after_resolved_offset_ms"]), (limit, cleared))

    def test_kubernetes_sweep_uses_archived_inputs_and_preserves_user_duration_labels(self):
        recorded = self.root / "original.json"
        initial = cli(self.source, "compare", *CHECKS, "--timeline-alertname", ALERT, "--before", RULES,
                      "--after", SAMPLES / "keep-firing.rules.yml", "--fixture-inputs-sha256=record",
                      "--promtool", PROMTOOL, "--json-report", recorded)
        self.assertEqual(initial.returncode, 0, initial.stderr)
        archive = self.root / "captured.zip"
        packed = cli(self.root, "pack-inputs", recorded, "--base-dir", self.source, "--output", archive)
        self.assertEqual(packed.returncode, 0, packed.stderr)
        shutil.rmtree(self.source)
        replay = self.root / "new checkout"
        replay.mkdir()
        kubernetes = replay / "queue rule.json"
        rule = {"alert": ALERT, "expr": 'worker_queue_depth{queue="payments"} > 100', "for": "1m", "keep_firing_for": "4m"}
        content = json.dumps({
            "apiVersion": "monitoring.coreos.com/v1", "kind": "PrometheusRule", "metadata": {"name": "queue"},
            "spec": {"groups": [{"name": "payment-queue", "interval": "1m", "rules": [rule]}]},
        }).encode()
        kubernetes.write_bytes(content)
        result = self.compare([
            "--rule-format=kubernetes", "--vary-alert", ALERT, "--keep-firing-for", "120s", "--keep-firing-for", "60s",
            "--fixture-inputs-archive", archive, "--fixture-inputs-manifest", recorded,
        ], directory=replay, rules=kubernetes.name)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(self.machine.read_bytes())
        self.assertTrue(report["passed"])
        self.assertEqual(report["sweep"]["passing_values"], ["120s", "60s"])
        for row, clears_at in zip(report["candidates"], (540_000, 480_000), strict=True):
            timeline = row["comparison"]["timeline"]
            self.assertEqual(timeline["resolution_gate"]["groups"][0]["before_resolved_offset_ms"], 660_000)
            self.assertEqual(timeline["resolution_gate"]["groups"][0]["after_resolved_offset_ms"], clears_at)
        self.assertEqual({file.name: file.read_bytes() for file in replay.iterdir()}, {kubernetes.name: content})

    def test_checkpoint_only_sweep_does_not_add_a_timing_gate(self):
        result = cli(self.source, "compare-candidates", FIXTURE, "--before", RULES, "--vary-alert", ALERT,
                     "--keep-firing-for", "4m", "--promtool", PROMTOOL, "--json-report", self.machine)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(self.machine.read_bytes())
        self.assertEqual(report["sweep"]["passing_values"], ["4m"])
        row, = report["candidates"]
        self.assertEqual(row["comparison"]["summary"]["after"], {"matched": 3, "total": 3})
        self.assertNotIn("timeline", row["comparison"])

    def test_invalid_modes_and_values_stop_before_promtool_or_report_writes(self):
        promtool = self.proxy()
        sweep = ["--vary-alert", ALERT, "--keep-firing-for", "1m"]
        for options in (
            [], ["--vary-alert", ALERT], ["--keep-firing-for", "0s"], [*sweep, "--candidate", "explicit", RULES],
            [*sweep, "--keep-firing-for", "60s"], [*sweep, "--keep-firing-for=-1m"],
            [*sweep, "--timeline-alertname", "NoCheckpointForThisAlert"],
            ["--vary-alert", "NoSuchAlert", "--keep-firing-for", "1m"],
        ):
            with self.subTest(options=options):
                result = self.compare(options, promtool=promtool)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertFalse(self.log.exists())
                self.assertFalse(self.machine.exists())
                self.assertFalse(self.junit.exists())

    def test_failure_during_second_generated_candidate_publishes_no_partial_report(self):
        result = self.compare(["--vary-alert", ALERT, "--keep-firing-for", "1m", "--keep-firing-for", "2m"],
                              promtool=self.proxy(fail_at=3))
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("2m", result.stderr)
        self.assertIn("test engine failure", result.stderr)
        self.assertEqual(len(self.log.read_text().splitlines()), 3)
        self.assertEqual(result.stdout, "")
        self.assertFalse(self.machine.exists())
        self.assertFalse(self.junit.exists())
