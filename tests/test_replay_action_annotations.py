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
from urllib.parse import unquote
from xml.etree import ElementTree
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demo"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))
CHECKOUT = Path("nested checkout")
WORKING_DIR = CHECKOUT / "on call"
LOCAL_FIXTURE = "payment 50%,:!incident.test.yml"
PINNED_FIXTURE = "archives/historical fixture.test.yml"
BUNDLE = "archives/payment!failure.zip"


@unittest.skipUnless(PROMTOOL and shutil.which("git"), "Git and promtool are required for Action replay")
class ReplayActionAnnotationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        workspace = tempfile.TemporaryDirectory()
        cls.addClassCleanup(workspace.cleanup)
        cls.workspace = Path(workspace.name)
        repo = cls.workspace / CHECKOUT
        (repo / "archives").mkdir(parents=True)
        (cls.workspace / WORKING_DIR).mkdir()
        subprocess.run([
            sys.executable, ROOT / "incident_to_promtool.py", "bundle", DEMO / "demo.json",
            "--matrix", DEMO / "incident.matrix.json", "--rule-file", DEMO / "before.rules.yml",
            "--output", repo / BUNDLE,
        ], check=True, capture_output=True, timeout=30)
        with ZipFile(repo / BUNDLE) as archive:
            fixture = archive.read("incident.test.yml")
        (repo / PINNED_FIXTURE).write_bytes(fixture)
        (cls.workspace / WORKING_DIR / LOCAL_FIXTURE).write_bytes(fixture)
        samples = {"queue": DEMO / "fanout", "churn": DEMO / "churn"}
        for name, sample in samples.items():
            subprocess.run([
                sys.executable, ROOT / "incident_to_promtool.py", sample / "demo.json",
                "--matrix", sample / "incident.matrix.json", "--output", cls.workspace / WORKING_DIR / f"{name}.test.yml",
            ], check=True, capture_output=True, timeout=30)

        def git(*args):
            subprocess.run([
                "git", "-C", repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={os.devnull}", *args,
            ], check=True, capture_output=True, timeout=30)

        shutil.copyfile(DEMO / "after.rules.yml", repo / "rules.yml")
        shutil.copyfile(DEMO / "kubernetes" / "after.yml", repo / "manifest.yml")
        for name, sample in samples.items():
            shutil.copyfile(sample / "before.rules.yml", repo / f"{name}.yml")
        git("init", "-q")
        git("add", "--", "archives", "rules.yml", "manifest.yml", "queue.yml", "churn.yml")
        git("commit", "-qm", "Capture original evidence and fast rule")
        git("rm", "--", BUNDLE, PINNED_FIXTURE)
        shutil.copyfile(DEMO / "before.rules.yml", repo / "rules.yml")
        for name, sample in samples.items():
            shutil.copyfile(sample / "after.rules.yml", repo / f"{name}.yml")
        rules = (repo / "rules.yml").read_bytes()
        (repo / "renamed.yml").write_bytes(rules.replace(b"PaymentErrorsHigh", b"PaymentPage"))
        git("add", "--", "rules.yml", "renamed.yml", "queue.yml", "churn.yml")
        git("commit", "-qm", "Delay the alert and remove historical captures")

    def action(self, status, *, reports=True, compact_checks=(), **inputs):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        runner = Path(directory.name)
        output, summary = runner / "outputs", runner / "summary"
        if compact_checks:
            summary.write_bytes(b" " * (1024 * 1024 - 1024))
        env = {key: value for key, value in os.environ.items() if not key.startswith("INCIDENT_")}
        env.update(
            RUNNER_TEMP=str(runner), GITHUB_WORKSPACE=str(self.workspace), GITHUB_OUTPUT=str(output),
            GITHUB_STEP_SUMMARY=str(summary), INCIDENT_REPO_PATH=str(WORKING_DIR), INCIDENT_ACTION_PATH=str(ROOT),
            INCIDENT_RULE_FILES="rules.yml", INCIDENT_BEFORE_REF="HEAD^", INCIDENT_AFTER_REF="HEAD",
            INCIDENT_RULE_FORMAT="prometheus", INCIDENT_PROMTOOL_PATH=PROMTOOL,
        )
        env.update(inputs)
        result = subprocess.run(["bash", ROOT / "scripts/replay-action.sh"], env=env,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        lines = result.stdout.splitlines()
        errors = [(i, line) for i, line in enumerate(lines) if line.startswith("::error")]
        if not reports:
            self.assertEqual(errors, [])
            self.assertEqual(list(runner.iterdir()), [])
            return result.stderr

        token, = [line.removeprefix("::stop-commands::") for line in lines if line.startswith("::stop-commands::")]
        resume = lines.index(f"::{token}::")
        self.assertLess(lines.index(f"::stop-commands::{token}"), resume)
        annotations = []
        for index, line in errors:
            self.assertGreater(index, resume)
            header, message = line.removeprefix("::error").strip().split("::", 1)
            properties = dict(part.split("=", 1) for part in header.split(",") if part)
            annotations.append(({key: unquote(value) for key, value in properties.items()}, unquote(message)))
        values = dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines())
        if compact_checks:
            self.assertLessEqual(summary.stat().st_size, 1024 * 1024)
            preview = summary.read_text().lstrip()
            for expected in compact_checks:
                self.assertIn(expected, preview)
        else:
            self.assertEqual(summary.read_bytes(), Path(values["report-path"]).read_bytes())
        self.assertTrue(ElementTree.parse(values["junit-report-path"]).findall(".//testcase"))
        return annotations, values, json.loads(Path(values["json-report-path"]).read_bytes())

    def test_regression_marks_local_fixture_relative_to_working_directory(self):
        annotations, outputs, report = self.action(1, INCIDENT_FIXTURE=LOCAL_FIXTURE, INCIDENT_GATE="regressions")

        (props, message), = annotations
        self.assertEqual(props["file"], (WORKING_DIR / LOCAL_FIXTURE).as_posix())
        self.assertIn("newly failed", message.lower())
        self.assertIn("PaymentErrorsHigh", message)
        self.assertIn("420s", message)
        self.assertEqual(outputs["newly-failed"], "1")
        self.assertEqual(report["gate"], {"mode": "regressions", "passed": False})
        self.assertNotIn("alert-coverage-passed", outputs)
        self.assertNotIn("--alert-coverage", Path(outputs["replay-script-path"]).read_text())

    def test_strict_marks_existing_mismatch_in_pinned_fixture_removed_from_checkout(self):
        annotations, outputs, report = self.action(
            1, INCIDENT_FIXTURE=PINNED_FIXTURE, INCIDENT_FIXTURE_REF="HEAD^", INCIDENT_BEFORE_REF="HEAD",
        )

        (props, message), = annotations
        self.assertEqual(props["file"], (CHECKOUT / PINNED_FIXTURE).as_posix())
        self.assertIn("still failing", message.lower())
        self.assertIn("PaymentErrorsHigh", message)
        self.assertIn("420s", message)
        self.assertEqual(outputs["newly-failed"], "0")
        self.assertEqual(report["gate"], {"mode": "strict", "passed": False})
        self.assertEqual(report["summary"]["still_failing"], 1)

    def test_fixture_outside_workspace_has_actionable_unattached_annotation(self):
        with tempfile.TemporaryDirectory() as directory:
            external = Path(directory) / "external fixture.test.yml"
            shutil.copyfile(self.workspace / WORKING_DIR / LOCAL_FIXTURE, external)
            link = self.workspace / WORKING_DIR / "linked fixture.test.yml"
            link.symlink_to(external)
            self.addCleanup(link.unlink)
            for fixture in (str(external), link.name):
                with self.subTest(fixture=fixture):
                    annotations, outputs, _ = self.action(1, INCIDENT_FIXTURE=fixture)
                    (props, message), = annotations
                    self.assertNotIn("file", props)
                    self.assertIn("PaymentErrorsHigh", message)
                    self.assertIn("420s", message)
                    self.assertEqual(outputs["newly-failed"], "1")

    def test_permitted_existing_mismatch_and_explicit_opt_out_preserve_reports(self):
        for status, gate, options in (
            (0, "regressions", {}),
            (1, "strict", {"INCIDENT_ANNOTATIONS": "false"}),
        ):
            with self.subTest(gate=gate):
                annotations, outputs, report = self.action(
                    status, INCIDENT_FIXTURE=LOCAL_FIXTURE, INCIDENT_GATE=gate, INCIDENT_BEFORE_REF="HEAD", **options,
                )
                self.assertEqual(annotations, [])
                self.assertEqual(outputs["newly-failed"], "0")
                self.assertEqual(report["summary"]["still_failing"], 1)
                self.assertEqual(report["gate"], {"mode": gate, "passed": status == 0})

    def test_timing_and_coverage_failures_attach_to_the_exact_pinned_zip(self):
        annotations, outputs, report = self.action(
            1, INCIDENT_BUNDLE=BUNDLE, INCIDENT_GATE="regressions", INCIDENT_TIMELINE_ALERTNAME="PaymentErrorsHigh",
            INCIDENT_TIMELINE_END="10m", INCIDENT_TIMELINE_FIRE_BY="7m", INCIDENT_BUNDLE_MAX_GAP="29s",
            INCIDENT_BUNDLE_REQUIRED_METRICS="missing_payment_metric",
        )

        self.assertTrue(report["gate"]["passed"])
        self.assertEqual(report["summary"]["still_failing"], 1)
        self.assertEqual((outputs["newly-failed"], outputs["timeline-passed"], outputs["bundle-coverage-passed"]),
                         ("0", "false", "false"))
        self.assertEqual([props["file"] for props, _ in annotations], [(CHECKOUT / BUNDLE).as_posix()] * 2)
        timing, = [message for props, message in annotations if "timing" in props["title"].lower()]
        coverage, = [message for props, message in annotations if "coverage" in props["title"].lower()]
        for detail in ("PaymentErrorsHigh", "420s", "570s"):
            self.assertIn(detail, timing)
        for detail in ("29s", "30s", "missing_payment_metric"):
            self.assertIn(detail, coverage)

    def coverage_action(self, status, mode, **inputs):
        if not importlib.util.find_spec("yaml"):
            self.skipTest("PyYAML is required for offline alert coverage")
        # Exercise the Action's installation path offline, using the test interpreter for replay.
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        python = Path(directory.name) / "python3"
        python.write_text(
            '#!/bin/sh\nset -eu\n'
            'if [ "$1 $2" = "-m venv" ]; then\n'
            '  mkdir -p "$3/bin" && ln -s "$0" "$3/bin/python"\n'
            'elif [ "$1 $2" = "-m pip" ]; then\n'
            '  echo "$*" >> "$INSTALL_LOG"\n'
            'else\n'
            f'  exec {shlex.quote(sys.executable)} "$@"\n'
            'fi\n'
        )
        python.chmod(0o700)
        log = python.with_name("install.log")
        result = self.action(status, INCIDENT_ALERT_COVERAGE=mode, PIP_NO_INDEX="1", INSTALL_LOG=str(log),
                             PATH=directory.name + os.pathsep + os.environ["PATH"], **inputs)
        self.assertEqual(log.read_text().splitlines(), ["-m pip install --disable-pip-version-check PyYAML==6.0.3"])
        return result

    def test_instance_limit_reports_first_excess_and_peak_and_replays_local_inputs(self):
        details = ("QueueBacklog", "group 1", "2 instances were firing at 120s", "limit of 1",
                   "Candidate peak 3 at 180s", "Baseline peak 1")
        annotations, outputs, report = self.action(
            1, INCIDENT_FIXTURE="queue.test.yml", INCIDENT_RULE_FILES="queue.yml",
            INCIDENT_TIMELINE_ALERTNAME="QueueBacklog", INCIDENT_TIMELINE_END="5m",
            INCIDENT_TIMELINE_MAX_FIRING_INSTANCES="1", INCIDENT_ARCHIVE_WORKING_INPUTS="true",
            compact_checks=("Timing gate **Failed**", *details),
        )
        self.assertTrue(report["gate"]["passed"])
        self.assertEqual((outputs["newly-failed"], outputs["timeline-passed"]), ("0", "false"))
        (props, message), = annotations
        self.assertEqual(props["file"], (WORKING_DIR / "queue.test.yml").as_posix())
        for detail in details:
            self.assertIn(detail, message)
        self.assert_archived_failure_replays(outputs, "--timeline-max-firing-instances=1")

    def assert_archived_failure_replays(self, outputs, option):
        script = Path(outputs["replay-script-path"])
        self.assertIn(option, script.read_text())
        cli = script.with_name("incident-to-promtool")
        cli.write_text(
            f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(ROOT / "incident_to_promtool.py"))} "$@"\n'
        )
        cli.chmod(0o700)
        replay, junit = script.with_name("again.json"), script.with_name("again.xml")
        result = subprocess.run(
            ["sh", script, "--promtool", PROMTOOL, "--json-report", replay, "--junit-report", junit],
            cwd=self.workspace / CHECKOUT, env={**os.environ, "PATH": str(script.parent) + os.pathsep + os.environ["PATH"]},
            capture_output=True, timeout=30,
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(replay.read_bytes(), Path(outputs["json-report-path"]).read_bytes())
        self.assertEqual(junit.read_bytes(), Path(outputs["junit-report-path"]).read_bytes())

    def test_instance_limit_respects_label_scope_and_zero_in_a_policy(self):
        inputs = {"INCIDENT_FIXTURE": "queue.test.yml", "INCIDENT_RULE_FILES": "queue.yml"}
        annotations, outputs, _ = self.action(
            0, INCIDENT_TIMELINE_ALERTNAME="QueueBacklog", INCIDENT_TIMELINE_END="5m",
            INCIDENT_TIMELINE_MATCH_LABELS="pod=worker-1", INCIDENT_TIMELINE_MAX_FIRING_INSTANCES="1", **inputs,
        )
        self.assertEqual((outputs["timeline-passed"], annotations), ("true", []))

        message = self.scoped_policy_failure(inputs, "max_firing_instances")
        for text in ("1 instance was firing at 120s", "limit of 0", "Baseline peak 0"):
            self.assertIn(text, message)

    def scoped_policy_failure(self, inputs, limit):
        policy = self.workspace / WORKING_DIR / "instances.json"
        policy.write_text(json.dumps({"schema_version": 1, "checks": [
            {"alertname": "QueueBacklog", "end": "5m", "match_labels": {"pod": pod}, limit: cap}
            for pod, cap in (("worker-1", 1), ("worker-2", 0))
        ]}))
        self.addCleanup(policy.unlink)
        annotations, outputs, report = self.action(
            1, INCIDENT_TIMELINE_POLICY=policy.name, compact_checks=("Timing policy **Failed**", "worker-2"), **inputs,
        )
        self.assertEqual(outputs["timeline-passed"], "false")
        self.assertEqual([c["passed"] for c in report["timeline_policy"]["checks"]], [True, False])
        (_, message), = annotations
        self.assertIn('QueueBacklog{pod="worker-2"}', message)
        return message

    def test_distinct_instance_failure_replays_even_when_peak_passes(self):
        details = ("distinct instance count", "limit of 1 at 120s (2 observed)", "Candidate total 3",
                   "Baseline total 1", "Varying labels include pod")
        annotations, outputs, report = self.action(
            1, INCIDENT_FIXTURE="churn.test.yml", INCIDENT_RULE_FILES="churn.yml",
            INCIDENT_TIMELINE_ALERTNAME="QueueBacklog", INCIDENT_TIMELINE_END="5m",
            INCIDENT_TIMELINE_MAX_FIRING_INSTANCES="1", INCIDENT_TIMELINE_MAX_DISTINCT_INSTANCES="1",
            INCIDENT_ARCHIVE_WORKING_INPUTS="true", compact_checks=("Timing gate **Failed**", *details),
        )
        self.assertTrue(report["gate"]["passed"])
        self.assertTrue(report["timeline"]["instance_gate"]["passed"])
        self.assertFalse(report["timeline"]["distinct_instance_gate"]["passed"])
        self.assertEqual((outputs["newly-failed"], outputs["timeline-passed"]), ("0", "false"))
        (props, message), = annotations
        self.assertEqual(props["file"], (WORKING_DIR / "churn.test.yml").as_posix())
        self.assertNotIn("worker-", message)
        for detail in details:
            self.assertIn(detail, message)
        self.assert_archived_failure_replays(outputs, "--timeline-max-distinct-instances=1")

    def test_distinct_limit_counts_returning_pod_once_and_respects_zero_in_policy(self):
        inputs = {"INCIDENT_FIXTURE": "churn.test.yml", "INCIDENT_RULE_FILES": "churn.yml"}
        annotations, outputs, _ = self.action(
            0, INCIDENT_TIMELINE_ALERTNAME="QueueBacklog", INCIDENT_TIMELINE_END="5m",
            INCIDENT_TIMELINE_MAX_DISTINCT_INSTANCES="3", **inputs,
        )
        self.assertEqual((outputs["timeline-passed"], annotations), ("true", []))
        message = self.scoped_policy_failure(inputs, "max_distinct_instances")
        self.assertIn("limit of 0 at 120s (1 observed)", message)
        self.assertNotIn("Varying labels", message)

    def test_distinct_limit_quotes_and_bounds_varying_label_names(self):
        fixture = self.workspace / WORKING_DIR / "labels.test.yml"
        data = json.loads(fixture.with_name("churn.test.yml").read_bytes())
        group, = data["tests"]
        names = ("a<id>\n%0A", "b" * 200, "cluster", "zone")
        for i, series in enumerate(group["input_series"], start=1):
            keys = ",".join(f'{json.dumps(name)}="worker-{i}"' for name in names)
            series["series"] = f'queue{{{keys},service="checkout"}}'
        for checkpoint in group["alert_rule_test"]:
            for alert in checkpoint["exp_alerts"]:
                labels = alert["exp_labels"]
                labels.update(dict.fromkeys(names, labels.pop("pod")))
        fixture.write_text(json.dumps(data))
        self.addCleanup(fixture.unlink)
        annotations, _, _ = self.action(
            1, INCIDENT_FIXTURE=fixture.name, INCIDENT_RULE_FILES="churn.yml",
            INCIDENT_TIMELINE_ALERTNAME="QueueBacklog", INCIDENT_TIMELINE_END="5m",
            INCIDENT_TIMELINE_MAX_DISTINCT_INSTANCES="1", compact_checks=("a&#60;id&#62;", "1 more"),
        )
        (_, message), = annotations
        self.assertIn(r'"a<id>\n%0A"', message)
        self.assertNotIn("b" * 50, message)
        self.assertNotIn("zone", message)
        self.assertNotIn("worker-", message)

    def test_quiet_fixture_requires_positive_expectation_and_replays_the_same_gate(self):
        fixture = self.workspace / WORKING_DIR / "quiet.test.yml"
        data = json.loads(fixture.with_name(LOCAL_FIXTURE).read_bytes())
        data["tests"][0]["alert_rule_test"].pop()
        fixture.write_text(json.dumps(data))
        self.addCleanup(fixture.unlink)
        annotations, outputs, report = self.coverage_action(1, "positive", INCIDENT_FIXTURE=fixture.name)
        self.assertTrue(report["gate"]["passed"])
        self.assertEqual(outputs["alert-coverage-passed"], "false")
        (props, message), = annotations
        self.assertEqual(props["file"], (WORKING_DIR / fixture.name).as_posix())
        self.assertIn("No positive checkpoint for PaymentErrorsHigh", message)
        for key in ("report-path", "replay-script-path"):
            text = Path(outputs[key]).read_text()
            self.assertIn("--alert-coverage=positive", text)
            self.assertIn("PyYAML 6.0.3", text)

    def test_bundle_coverage_links_missing_name_and_leaves_untested_candidate_unattached(self):
        annotations, outputs, report = self.coverage_action(
            1, "all", INCIDENT_BUNDLE=BUNDLE, INCIDENT_GATE="regressions", INCIDENT_RULE_FILES="renamed.yml",
            INCIDENT_BUNDLE_MAX_GAP="30s", INCIDENT_TIMELINE_ALERTNAME="PaymentErrorsHigh",
            INCIDENT_TIMELINE_END="10m", INCIDENT_TIMELINE_QUIET_THROUGH="90s",
            compact_checks=("Alert coverage (all) **Failed**", "Missing alert rule", "replay-script-path"),
        )
        self.assertTrue(report["gate"]["passed"])
        self.assertEqual((outputs["newly-failed"], outputs["timeline-passed"], outputs["bundle-coverage-passed"],
                          outputs["alert-coverage-passed"]), ("0", "true", "true", "false"))
        self.assertEqual(len(annotations), 2)
        files = {message.splitlines()[-1]: props.get("file") for props, message in annotations}
        self.assertEqual(files, {"Missing alert rule for PaymentErrorsHigh.": (CHECKOUT / BUNDLE).as_posix(),
                                 "No checkpoints for PaymentPage.": None})
        self.assertIn("--alert-coverage=all", Path(outputs["replay-script-path"]).read_text())
        self.assertIn("Reproduce locally", Path(outputs["report-path"]).read_text())

    def test_pinned_kubernetes_rule_coverage_passes_with_one_install(self):
        annotations, outputs, report = self.coverage_action(
            0, "referenced", INCIDENT_FIXTURE=PINNED_FIXTURE, INCIDENT_FIXTURE_REF="HEAD^",
            INCIDENT_RULE_FILES="manifest.yml", INCIDENT_RULE_FORMAT="kubernetes",
        )
        self.assertTrue(report["alert_coverage"]["passed"])
        self.assertEqual(outputs["alert-coverage-passed"], "true")
        self.assertEqual(annotations, [])
        self.assertNotIn("Reproduce locally", Path(outputs["report-path"]).read_text())
        self.assertIn("--alert-coverage=referenced", Path(outputs["replay-script-path"]).read_text())

    def test_invalid_input_produces_no_annotations_or_reports(self):
        for inputs, expected in (
            ({"INCIDENT_ANNOTATIONS": "sometimes"}, "annotations"),
            ({"INCIDENT_ALERT_COVERAGE": "unknown"}, "alert-coverage"),
            ({"INCIDENT_TIMELINE_MAX_FIRING_INSTANCES": "0"}, "timeline-alertname"),
            ({"INCIDENT_TIMELINE_POLICY": "timing.json", "INCIDENT_TIMELINE_MAX_FIRING_INSTANCES": "0"}, "timeline-policy"),
            ({"INCIDENT_TIMELINE_MAX_DISTINCT_INSTANCES": "0"}, "timeline-alertname"),
            ({"INCIDENT_TIMELINE_MAX_DISTINCT_INSTANCES": " "}, "timeline-max-distinct-instances"),
            ({"INCIDENT_TIMELINE_POLICY": "policy", "INCIDENT_TIMELINE_MAX_DISTINCT_INSTANCES": "0"}, "timeline-policy"),
            ({"INCIDENT_FIXTURE_REF": "unavailable-fixture-ref"}, "unavailable-fixture-ref"),
        ):
            with self.subTest(inputs=inputs):
                diagnostic = self.action(2, reports=False, INCIDENT_FIXTURE=LOCAL_FIXTURE, **inputs)
                self.assertIn(expected, diagnostic.lower())


if __name__ == "__main__":
    unittest.main()
