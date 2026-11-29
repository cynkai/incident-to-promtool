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


ROOT = Path(__file__).resolve().parents[1]
BROKEN = "archives/broken 70%,:\ncase.zip"
GATED = "archives/gated.zip"
PASSING = "archives/ok.zip"


@unittest.skipUnless(shutil.which("git"), "The verification action requires Git")
class VerifyActionAnnotationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.workspace = Path(directory.name)
        cls.repo = cls.workspace / "nested checkout"
        (cls.repo / "archives").mkdir(parents=True)
        demo = ROOT / "demo"
        subprocess.run([
            sys.executable, ROOT / "incident_to_promtool.py", "bundle", demo / "demo.json", "--matrix",
            demo / "incident.matrix.json", "--output", cls.repo / GATED,
        ], check=True, capture_output=True, timeout=30)
        shutil.copyfile(cls.repo / GATED, cls.repo / PASSING)
        (cls.repo / BROKEN).write_bytes(b"damaged archive")
        (cls.repo / "policy.json").write_text(json.dumps({"schema_version": 1, "checks": [
            {"source": BROKEN, "max_gap": "30s"}, {"source": PASSING, "max_gap": "30s"},
            {"source": GATED, "max_gap": "29s", "required_metrics": ["missing_signal"]},
        ]}), encoding="utf-8")
        for args in (["init", "--quiet"], ["add", "."], ["commit", "--quiet", "-m", "Bundle fixtures"]):
            subprocess.run([
                "git", "-C", cls.repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={os.devnull}", *args,
            ], check=True, capture_output=True, timeout=30)

    def action(self, status, *, reports=True, workspace=None, **inputs):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        runner_temp = Path(work.name)
        output = runner_temp / "outputs"
        summary = runner_temp / "summary"
        env = {k: v for k, v in os.environ.items() if not k.startswith("INCIDENT_")}
        env.update(
            GITHUB_WORKSPACE=str(workspace or self.workspace), RUNNER_TEMP=work.name,
            GITHUB_OUTPUT=str(output), GITHUB_STEP_SUMMARY=str(summary),
            INCIDENT_REPO_PATH=str(self.repo / "archives"), **inputs,
        )
        result = subprocess.run(
            [sys.executable, "-I", ROOT / "verify-bundle" / "run.py"], env=env, cwd=env["GITHUB_WORKSPACE"],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        lines = result.stdout.splitlines()
        annotations = []
        for i, line in enumerate(lines):
            if line.startswith("::error"):
                token = next(s.removeprefix("::stop-commands::") for s in lines[:i] if s.startswith("::stop-commands::"))
                self.assertIn(f"::{token}::", lines[:i])
                header, message = line.removeprefix("::error").split("::", 1)
                properties = dict(pair.split("=", 1) for pair in header.split(",") if pair.strip())
                annotations.append(({key.strip(): unquote(value) for key, value in properties.items()}, unquote(message)))
        if not reports:
            self.assertEqual(list(runner_temp.iterdir()), [])
            return annotations, None, result.stdout
        values = dict(line.split("=", 1) for line in output.read_text().splitlines())
        self.assertEqual(values["passed"], str(status == 0).lower())
        self.assertEqual(summary.read_bytes(), Path(values["report-path"]).read_bytes())
        ElementTree.parse(values["junit-report-path"])
        return annotations, json.loads(Path(values["json-report-path"]).read_bytes()), result.stdout

    def test_two_failed_archives_get_one_file_annotation_each_with_actionable_details(self):
        annotations, report, log = self.action(2, INCIDENT_BUNDLE_DIR="archives", INCIDENT_BUNDLE_COVERAGE_POLICY="policy.json")
        self.assertEqual(report["summary"], {"total": 3, "errors": 1, "coverage_failed": 1, "passed": 1})
        self.assertEqual([props["file"] for props, _ in annotations], [f"nested checkout/{path}" for path in (BROKEN, GATED)])
        self.assertIn("broken 70%25%2C%3A%0Acase.zip", log)
        self.assertIn(BROKEN, annotations[0][1])
        self.assertIn(report["bundles"][0]["error"], annotations[0][1])
        message = annotations[1][1]
        for expected in (GATED, "29s", "30s", "inter-sample gap", "missing_signal",
                         "2025-01-01T00:00:00+00:00", "2025-01-01T00:00:30+00:00"):
            self.assertIn(expected, message)

    def test_success_no_changes_and_opt_out_keep_reports_without_annotations(self):
        for status, total, inputs in (
            (0, 1, {"INCIDENT_BUNDLES": PASSING}),
            (0, 0, {"INCIDENT_BUNDLE_DIR": "archives", "INCIDENT_CHANGED_SINCE": "HEAD"}),
            (2, 3, {"INCIDENT_BUNDLE_DIR": "archives", "INCIDENT_ANNOTATIONS": "false"}),
        ):
            with self.subTest(inputs=inputs):
                annotations, report, _ = self.action(status, **inputs)
                self.assertEqual(annotations, [])
                self.assertEqual(report["summary"]["total"], total)

    def test_external_repository_uses_unattached_annotation(self):
        with tempfile.TemporaryDirectory() as workspace:
            annotations, _, _ = self.action(1, workspace=workspace, INCIDENT_BUNDLES=GATED, INCIDENT_BUNDLE_MAX_GAP="29s")
        (props, message), = annotations
        self.assertNotIn("file", props)
        self.assertIn(GATED, message)

    def test_maximum_ten_annotations_preserves_all_failed_bundles(self):
        paths = [f"archives/missing-{i:02}.zip" for i in range(12)]
        annotations, report, log = self.action(2, INCIDENT_BUNDLES="\n".join(paths))
        self.assertEqual([props["file"] for props, _ in annotations], [f"nested checkout/{path}" for path in paths[:10]])
        self.assertEqual([row["bundle_path"] for row in report["bundles"]], paths)
        self.assertEqual(report["summary"]["errors"], 12)
        self.assertRegex(log, r"(?im)^(?!::).*\b2\b.*(?:report|annotation)")

    def test_invalid_inputs_emit_no_archive_annotations_or_reports(self):
        for inputs in ({"INCIDENT_ANNOTATIONS": "sometimes"}, {"INCIDENT_BUNDLE_REF": "unknown-ref"}):
            with self.subTest(inputs=inputs):
                annotations, _, _ = self.action(2, reports=False, INCIDENT_BUNDLES=PASSING, **inputs)
                self.assertEqual(annotations, [])


if __name__ == "__main__":
    unittest.main()
