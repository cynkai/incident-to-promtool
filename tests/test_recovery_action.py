import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from urllib.parse import unquote


ROOT = Path(__file__).resolve().parents[1]
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))
ALERT, FIXTURE = "PulseActive", "pulse.test.yml"
REPEATED = "repeated pulse.test.yml"
QUIET = "quiet pulse.test.yml"
REGIONAL = "regional pulse.test.yml"
TENANT = r"blue team's $zone=1\api"


@unittest.skipUnless(PROMTOOL and shutil.which("git"), "Git and promtool are required for Action replay")
class RecoveryActionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.workspace = Path(temporary.name)
        cls.repo = cls.workspace / "checkout"
        cls.repo.mkdir()
        fixture = {"evaluation_interval": "30s", "tests": [{
            "interval": "30s", "input_series": [{"series": "pulse", "values": "0 1 1 0 0 0 0 0 0"}],
            "alert_rule_test": [
                {"eval_time": "60s", "alertname": ALERT, "exp_alerts": [{}]},
                {"eval_time": "210s", "alertname": ALERT, "exp_alerts": []},
            ],
        }]}
        (cls.repo / FIXTURE).write_text(json.dumps(fixture), encoding="utf-8")
        fixture["tests"][0]["input_series"][0]["values"] = "0 1 1 0 1 0 1 0 0"
        (cls.repo / REPEATED).write_text(json.dumps(fixture), encoding="utf-8")
        fixture["tests"][0] = {
            "interval": "30s",
            "input_series": [{"series": 'pulse{region="east"}', "values": "0 1 0 0 0 0"}],
            "alert_rule_test": [
                {"eval_time": offset, "alertname": ALERT, "exp_alerts": []} for offset in ("0s", "150s")
            ],
        }
        (cls.repo / QUIET).write_text(json.dumps(fixture), encoding="utf-8")
        regions = {"west": "0 1 1 1", "east": "0 0 0 1"}
        fixture["tests"][0] = {
            "interval": "30s",
            "input_series": [
                {"series": f'pulse{{region="{region}",tenant={json.dumps(TENANT)}}}', "values": values}
                for region, values in regions.items()
            ],
            "alert_rule_test": [
                {"eval_time": "0s", "alertname": ALERT, "exp_alerts": []},
                {"eval_time": "90s", "alertname": ALERT, "exp_alerts": [
                    {"exp_labels": {"region": region, "tenant": TENANT}} for region in regions
                ]},
            ],
        }
        (cls.repo / REGIONAL).write_text(json.dumps(fixture), encoding="utf-8")
        policy = {"schema_version": 1, "checks": [
            {"alertname": ALERT, "end": "4m", "fire_by": "1m", "resolve_by": "3m", "max_refires": 0},
        ]}
        (cls.repo / "timing.json").write_text(json.dumps(policy), encoding="utf-8")
        regional_policy = {"schema_version": 1, "checks": [
            {"alertname": ALERT, "end": "90s", "quiet_through": "30s", "fire_by": "90s",
             "match_labels": {"region": region}} for region in ("east", "west")
        ]}
        (cls.repo / "regional.json").write_text(json.dumps(regional_policy), encoding="utf-8")
        rule = f"groups:\n- name: pulse\n  rules:\n  - alert: {ALERT}\n    expr: pulse > 0\n"
        (cls.repo / "rules.yml").write_text(rule, encoding="utf-8")

        def git(*arguments):
            subprocess.run(["git", "-C", cls.repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                            "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={os.devnull}", *arguments],
                           check=True, capture_output=True, timeout=15)

        git("init", "-q")
        git("add", ".")
        git("commit", "-qm", "Capture a one-minute gauge pulse")
        (cls.repo / "rules.yml").write_text(rule + "    keep_firing_for: 90s\n", encoding="utf-8")
        (cls.repo / "silent.yml").write_text(rule.replace("pulse > 0", "pulse > 2"), encoding="utf-8")
        git("add", ".")
        git("commit", "-qm", "Extend the alert after the pulse")
        executable = cls.workspace / "incident-to-promtool"
        executable.write_text(
            f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(ROOT / "incident_to_promtool.py"))} "$@"\n',
            encoding="utf-8",
        )
        executable.chmod(0o755)

    def action(self, status, *, compact=False, **inputs):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        runner = Path(temporary.name)
        summary, outputs = runner / "summary.md", runner / "outputs"
        prefix = b" " * (1024 * 1024 - 1500) if compact else b""
        summary.write_bytes(prefix)
        env = {key: value for key, value in os.environ.items() if not key.startswith("INCIDENT_")}
        env.update(
            RUNNER_TEMP=str(runner), GITHUB_WORKSPACE=str(self.workspace), GITHUB_STEP_SUMMARY=str(summary),
            GITHUB_OUTPUT=str(outputs), INCIDENT_REPO_PATH=self.repo.name, INCIDENT_ACTION_PATH=str(ROOT),
            INCIDENT_BEFORE_REF="HEAD^", INCIDENT_AFTER_REF="HEAD", INCIDENT_FIXTURE=FIXTURE, INCIDENT_FIXTURE_REF="HEAD^",
            INCIDENT_RULE_FILES="rules.yml", INCIDENT_RULE_FORMAT="prometheus", INCIDENT_PROMTOOL_PATH=PROMTOOL,
        )
        env.update(inputs)
        result = subprocess.run(["bash", ROOT / "scripts/replay-action.sh"], env=env, capture_output=True,
                                text=True, timeout=30)
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        if status == 2:
            self.assertFalse(outputs.exists())
            self.assertEqual(summary.read_bytes(), prefix)
            return {}, [], result.stderr
        values = dict(line.split("=", 1) for line in outputs.read_text().splitlines())
        annotations = [unquote(line) for line in result.stdout.splitlines() if line.startswith("::error ")]
        return values, annotations, summary.read_bytes()[len(prefix):].decode()

    def assert_failure_replays(self, values):
        script = Path(values["replay-script-path"])
        replay = script.with_name("replayed.json")
        command = ["sh", script, "--promtool", PROMTOOL, "--json-report", replay]
        env = {**os.environ, "PATH": str(self.workspace) + os.pathsep + os.environ["PATH"]}
        result = subprocess.run(command, cwd=self.repo, env=env, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(replay.read_bytes(), Path(values["json-report-path"]).read_bytes())

    def test_resolution_only_failure_keeps_group_evidence_and_replays(self):
        values, annotations, preview = self.action(
            1, compact=True, INCIDENT_TIMELINE_ALERTNAME=ALERT, INCIDENT_TIMELINE_END="4m",
            INCIDENT_TIMELINE_RESOLVE_BY="2m",
        )
        self.assertEqual((values["newly-failed"], values["timeline-passed"]), ("0", "false"))
        annotation, = annotations
        self.assertIn("file=checkout/" + FIXTURE, annotation)
        self.assertIn("Timing gate **Failed**", preview)
        for text in (annotation, preview):
            for expected in (ALERT, "group 1", "120s", "150s", "180s", "90s"):
                self.assertIn(expected, text)
        self.assert_failure_replays(values)

    def test_scoped_deadline_fails_for_east_and_replays_literal_labels(self):
        timing = {
            "INCIDENT_FIXTURE": REGIONAL, "INCIDENT_TIMELINE_ALERTNAME": ALERT,
            "INCIDENT_TIMELINE_END": "90s", "INCIDENT_TIMELINE_FIRE_BY": "1m",
        }
        aggregate, _, _ = self.action(0, **timing)
        self.assertEqual(aggregate["timeline-passed"], "true")
        values, annotations, preview = self.action(
            1, compact=True, INCIDENT_TIMELINE_MATCH_LABELS=f"region=east\r\n\r\ntenant={TENANT}\n", **timing,
        )
        self.assertEqual((values["newly-failed"], values["timeline-passed"]), ("0", "false"))
        report = json.loads(Path(values["json-report-path"]).read_bytes())
        self.assertTrue(report["gate"]["passed"])
        self.assertEqual(report["timeline"]["match_labels"], {"region": "east", "tenant": TENANT})
        annotation, = annotations
        self.assertIn("file=checkout/" + REGIONAL, annotation)
        self.assertIn('region="east"', annotation)
        self.assertIn('region="east"', preview)
        self.assert_failure_replays(values)

    def test_quiet_only_gate_catches_a_pulse_between_passing_checkpoints(self):
        timing = {
            "INCIDENT_FIXTURE": QUIET, "INCIDENT_TIMELINE_ALERTNAME": ALERT,
            "INCIDENT_TIMELINE_END": "150s", "INCIDENT_TIMELINE_MATCH_LABELS": "region=east",
        }
        passed, annotations, _ = self.action(0, INCIDENT_TIMELINE_QUIET_THROUGH="0s", **timing)
        self.assertEqual((passed["timeline-passed"], annotations), ("true", []))
        values, annotations, preview = self.action(1, compact=True, INCIDENT_TIMELINE_QUIET_THROUGH="1m", **timing)
        self.assertEqual((values["newly-failed"], values["timeline-passed"]), ("0", "false"))
        report = json.loads(Path(values["json-report-path"]).read_bytes())
        self.assertEqual(report["summary"]["after"], {"matched": 2, "total": 2})
        annotation, = annotations
        self.assertIn("file=checkout/" + QUIET, annotation)
        for text in (annotation, preview):
            for expected in ('PulseActive{region="east"}', "quiet through 60s", "group 1", "first fired at 30s",
                             "2 firing ticks"):
                self.assertIn(expected, text)
        self.assertIn("--timeline-quiet-through=1m", Path(values["replay-script-path"]).read_text())
        self.assert_failure_replays(values)

    def test_quiet_policy_reports_only_the_region_firing_at_the_boundary(self):
        values, annotations, preview = self.action(
            1, compact=True, INCIDENT_FIXTURE=REGIONAL, INCIDENT_TIMELINE_POLICY="regional.json",
        )
        self.assertEqual(values["timeline-passed"], "false")
        annotation, = annotations
        for text in (annotation, preview):
            self.assertIn('region="west"', text)
            self.assertNotIn('region="east"', text)
            self.assertIn("quiet through 30s", text)
            self.assertIn("1 firing tick in the quiet window", text)
        self.assert_failure_replays(values)

    def test_quiet_input_requires_an_individual_timeline(self):
        for options, diagnostic in (
            ({}, "timeline-alertname"),
            ({"INCIDENT_TIMELINE_POLICY": "timing.json"}, "timeline-policy"),
        ):
            with self.subTest(options=options):
                _, _, error = self.action(2, INCIDENT_TIMELINE_QUIET_THROUGH="0s", **options)
                self.assertIn(diagnostic, error)

    def test_match_labels_require_individual_timing_inputs(self):
        for options, diagnostic in (
            ({"INCIDENT_TIMELINE_MATCH_LABELS": "region=east"}, "timeline-alertname"),
            ({"INCIDENT_TIMELINE_MATCH_LABELS": "region=east", "INCIDENT_TIMELINE_POLICY": "timing.json"},
             "timeline-policy"),
            ({"INCIDENT_TIMELINE_MATCH_LABELS": " \r\n\t"}, "timeline-match-labels"),
        ):
            with self.subTest(options=options):
                _, _, error = self.action(2, **options)
                self.assertIn(diagnostic, error)

    def test_policy_accepts_recovery_at_the_deadline(self):
        values, annotations, _ = self.action(0, INCIDENT_TIMELINE_POLICY="timing.json")
        self.assertEqual((values["timeline-passed"], annotations), ("true", []))
        check, = json.loads(Path(values["json-report-path"]).read_bytes())["timeline_policy"]["checks"]
        group, = check["resolution_gate"]["groups"]
        self.assertEqual((group["after_resolved_offset_ms"], group["status"]), (180_000, "passed"))
        self.assertEqual(check["refire_gate"]["groups"][0]["after_refires"], 0)

    def test_refire_only_gate_reports_first_excess_and_replays(self):
        values, annotations, preview = self.action(
            1, compact=True, INCIDENT_FIXTURE=REPEATED, INCIDENT_BEFORE_REF="HEAD", INCIDENT_AFTER_REF="HEAD^",
            INCIDENT_TIMELINE_ALERTNAME=ALERT, INCIDENT_TIMELINE_END="4m", INCIDENT_TIMELINE_MAX_REFIRES="0",
        )
        self.assertEqual((values["newly-failed"], values["timeline-passed"]), ("0", "false"))
        annotation, = annotations
        for text in (annotation.lower(), preview.lower()):
            for expected in ("group 1", "maximum refires 0", "refired 2 times", "120s", "baseline refired 0 times"):
                self.assertIn(expected, text)
        self.assert_failure_replays(values)

    def test_refire_gate_distinguishes_silent_candidate_and_rejects_invalid_inputs(self):
        timing = {"INCIDENT_TIMELINE_ALERTNAME": ALERT, "INCIDENT_TIMELINE_END": "4m"}
        values, annotations, preview = self.action(
            1, compact=True, INCIDENT_TIMELINE_MAX_REFIRES="0", INCIDENT_TIMELINE_FIRE_BY="60s",
            INCIDENT_RULE_FILES="", INCIDENT_BEFORE_RULE_FILES="rules.yml", INCIDENT_AFTER_RULE_FILES="silent.yml", **timing,
        )
        self.assertEqual(values["timeline-passed"], "false")
        annotation, = [line for line in annotations if "Alert timing failed" in line]
        for text in (annotation.lower(), preview.lower()):
            self.assertIn("maximum refires 0", text)
            self.assertIn("no candidate firing observed through 240s", text)
        for options, diagnostic in (
            ({**timing, "INCIDENT_TIMELINE_MAX_REFIRES": "-1"}, "refires"),
            ({"INCIDENT_TIMELINE_POLICY": "timing.json", "INCIDENT_TIMELINE_MAX_REFIRES": "0"}, "timeline-policy"),
        ):
            with self.subTest(options=options):
                _, _, error = self.action(2, **options)
                self.assertIn(diagnostic, error)

    def test_annotations_distinguish_continued_firing_from_no_candidate_firing(self):
        for options, reason in (
            ({}, "still firing"),
            ({"INCIDENT_RULE_FILES": "", "INCIDENT_BEFORE_RULE_FILES": "rules.yml",
              "INCIDENT_AFTER_RULE_FILES": "silent.yml"}, "no candidate firing"),
        ):
            with self.subTest(reason=reason):
                values, annotations, _ = self.action(
                    1, INCIDENT_TIMELINE_ALERTNAME=ALERT, INCIDENT_TIMELINE_END="150s",
                    INCIDENT_TIMELINE_RESOLVE_BY="2m", **options,
                )
                self.assertEqual(values["timeline-passed"], "false")
                timing, = [line for line in annotations if "Alert timing failed" in line]
                for detail in (reason, "150s", "90s"):
                    self.assertIn(detail, timing)
