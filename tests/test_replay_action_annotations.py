import json
import os
from pathlib import Path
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

        def git(*args):
            subprocess.run([
                "git", "-C", repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={os.devnull}", *args,
            ], check=True, capture_output=True, timeout=30)

        shutil.copyfile(DEMO / "after.rules.yml", repo / "rules.yml")
        git("init", "-q")
        git("add", "--", "archives", "rules.yml")
        git("commit", "-qm", "Capture original evidence and fast rule")
        git("rm", "--", BUNDLE, PINNED_FIXTURE)
        shutil.copyfile(DEMO / "before.rules.yml", repo / "rules.yml")
        git("add", "--", "rules.yml")
        git("commit", "-qm", "Delay the alert and remove historical captures")

    def action(self, status, *, reports=True, **inputs):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        runner = Path(directory.name)
        output, summary = runner / "outputs", runner / "summary"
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

    def test_invalid_input_produces_no_annotations_or_reports(self):
        for inputs, expected in (
            ({"INCIDENT_ANNOTATIONS": "sometimes"}, "annotations"),
            ({"INCIDENT_FIXTURE_REF": "unavailable-fixture-ref"}, "unavailable-fixture-ref"),
        ):
            with self.subTest(inputs=inputs):
                diagnostic = self.action(2, reports=False, INCIDENT_FIXTURE=LOCAL_FIXTURE, **inputs)
                self.assertIn(expected, diagnostic.lower())


if __name__ == "__main__":
    unittest.main()
