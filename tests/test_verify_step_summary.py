import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from xml.etree import ElementTree


ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demo"
LIMIT = 1024 * 1024
PASSING = [f"mixed/pass-{index:02}.zip" for index in range(24)]
COVERAGE = "mixed/y-coverage.zip"
BROKEN = "mixed/z-broken.zip"
MIXED = [*PASSING, COVERAGE, BROKEN]
LONG_LABEL = "지역" * 60_000


@unittest.skipUnless(shutil.which("git"), "The verification action requires Git")
class VerifyStepSummaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.repo = Path(directory.name) / "checkout"
        (cls.repo / "mixed").mkdir(parents=True)
        (cls.repo / "large").mkdir()

        def git(*args):
            return subprocess.check_output([
                "git", "-C", cls.repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={os.devnull}", *args,
            ], text=True).strip()

        def bundle(matrix, path):
            subprocess.run([
                sys.executable, ROOT / "incident_to_promtool.py", "bundle", DEMO / "demo.json",
                "--matrix", matrix, "--output", path,
            ], check=True, capture_output=True, timeout=30)

        git("init", "--quiet")
        git("commit", "--quiet", "--allow-empty", "-m", "Initial commit")
        cls.base = git("rev-parse", "HEAD")
        bundle(DEMO / "incident.matrix.json", cls.repo / COVERAGE)
        for path in PASSING:
            shutil.copyfile(cls.repo / COVERAGE, cls.repo / path)
        (cls.repo / BROKEN).write_bytes(b"invalid archive")
        checks = [{"source": path, "max_gap": "29s" if path == COVERAGE else "30s"} for path in MIXED]
        (cls.repo / "coverage.json").write_text(json.dumps({"schema_version": 1, "checks": checks}), encoding="utf-8")

        matrix = json.loads((DEMO / "incident.matrix.json").read_bytes())
        matrix["data"]["result"][0]["metric"]["route"] = LONG_LABEL
        raw = Path(directory.name) / "long-label.json"
        raw.write_text(json.dumps(matrix, ensure_ascii=False), encoding="utf-8")
        cls.large = [f"large/incident-{i}.zip" for i in range(3)]
        bundle(raw, cls.repo / cls.large[0])
        for path in cls.large[1:]:
            shutil.copyfile(cls.repo / cls.large[0], cls.repo / path)
        git("add", ".")
        git("commit", "--quiet", "-m", "Add incident archives and policy")
        cls.head = git("rev-parse", "HEAD")

    def action(self, status, *, prefix=b"", expect_reports=True, **inputs):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        temp = Path(directory.name)
        summary, outputs = temp / "summary", temp / "outputs"
        summary.write_bytes(prefix)
        env = {k: v for k, v in os.environ.items() if not k.startswith("INCIDENT_")}
        env.update(GITHUB_WORKSPACE=str(self.repo), RUNNER_TEMP=str(temp), GITHUB_OUTPUT=str(outputs),
                   GITHUB_STEP_SUMMARY=str(summary), **inputs)
        result = subprocess.run([sys.executable, "-I", ROOT / "verify-bundle/run.py"], cwd=self.repo,
                                env=env, text=True, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, status, result.stderr)
        if not expect_reports:
            self.assertEqual(list(temp.iterdir()), [summary])
            self.assertEqual(summary.read_bytes(), prefix)
            return
        files = dict(line.split("=", 1) for line in outputs.read_text().splitlines())
        self.assertEqual(files["passed"], str(status == 0).lower())
        return summary.read_bytes(), files, result.stdout

    def test_default_summary_prioritizes_late_failures_and_artifacts_keep_original_order(self):
        preview, files, log = self.action(2, INCIDENT_BUNDLE_DIR="mixed", INCIDENT_CHANGED_SINCE=self.base,
                                          INCIDENT_BUNDLE_COVERAGE_POLICY="coverage.json")
        report = json.loads(Path(files["json-report-path"]).read_bytes())
        self.assertEqual(report["summary"], {"total": 26, "passed": 24, "coverage_failed": 1, "errors": 1})
        self.assertEqual([row["bundle_path"] for row in report["bundles"]], MIXED)
        xml = ElementTree.parse(files["junit-report-path"])
        self.assertEqual([case.get("classname") for case in xml.findall(".//testsuite[@name='Bundle integrity']/testcase")], MIXED)
        full = Path(files["report-path"]).read_text(encoding="utf-8")
        self.assertEqual(sorted(MIXED, key=full.index), MIXED)
        self.assertEqual(sum(line.startswith("::error ") for line in log.splitlines()), 2)

        text = preview.decode()
        shown = [path for path in MIXED if path in text]
        self.assertEqual(sorted(shown, key=text.index), [COVERAGE, BROKEN, *PASSING[:23]])
        for marker in (self.head, self.base, "coverage.json", "29s", "30s",
                       "26 bundles checked. 24 passed, 1 failed coverage, 1 errors.",
                       "Showing 25 of 26 bundles", "report-path", "json-report-path", "junit-report-path"):
            self.assertIn(marker, text)

    def test_configured_limit_changes_only_the_summary(self):
        options = {"INCIDENT_BUNDLE_DIR": "mixed", "INCIDENT_BUNDLE_COVERAGE_POLICY": "coverage.json"}
        compact, files, log = self.action(2, INCIDENT_SUMMARY_MAX_BUNDLES="1", **options)
        full, all_files, _ = self.action(2, INCIDENT_SUMMARY_MAX_BUNDLES=str(len(MIXED)), **options)
        self.assertEqual([path for path in MIXED if path in compact.decode()], [COVERAGE])
        self.assertIn(b"Showing 1 of 26 bundles", compact)
        self.assertEqual(sum(line.startswith("::error ") for line in log.splitlines()), 2)
        self.assertEqual(full, Path(all_files["report-path"]).read_bytes())
        for output in ("report-path", "json-report-path", "junit-report-path"):
            self.assertEqual(Path(files[output]).read_bytes(), Path(all_files[output]).read_bytes())

    def test_multibyte_oversized_diagnostics_fit_without_truncating_full_reports(self):
        preview, files, _ = self.action(1, INCIDENT_BUNDLE_DIR="large", INCIDENT_BUNDLE_MAX_GAP="29s")
        full = Path(files["report-path"]).read_bytes()
        self.assertGreater(len(full), LIMIT)
        self.assertLess(len(full.decode()), LIMIT)
        self.assertLessEqual(len(preview), LIMIT)
        text = preview.decode()
        self.assertTrue(all(path in text for path in self.large))
        self.assertTrue("29s" in text and "00:00:30+00:00" in text)
        report = json.loads(Path(files["json-report-path"]).read_bytes())
        self.assertEqual(report["summary"]["coverage_failed"], 3)
        for row in report["bundles"]:
            self.assertTrue(LONG_LABEL in row["coverage"]["series"][0]["series"])
        failures = ElementTree.parse(files["junit-report-path"]).findall(".//failure")
        self.assertEqual(len(failures), 3)
        self.assertTrue(all(LONG_LABEL in node.text for node in failures))

    def test_preexisting_summary_uses_remaining_bytes_and_never_loses_prefix(self):
        options = {"INCIDENT_BUNDLES": PASSING[0]}
        full, _, _ = self.action(0, **options)
        for remaining in (len(full), 5, 0):
            with self.subTest(remaining=remaining):
                prefix = b"x" * (LIMIT - remaining - 1) + b"\n"
                summary, files, _ = self.action(0, prefix=prefix, **options)
                self.assertTrue(summary.startswith(prefix))
                self.assertLessEqual(len(summary), LIMIT)
                summary.decode()
                self.assertEqual(Path(files["report-path"]).read_bytes(), full)
                if remaining == len(full):
                    self.assertEqual(summary[len(prefix):], full)

    def test_invalid_summary_limits_are_rejected_before_creating_reports(self):
        for limit in ("0", "-1", "1.5", "invalid"):
            with self.subTest(limit=limit):
                self.action(2, prefix=b"previous\n", expect_reports=False, INCIDENT_BUNDLES=PASSING[0],
                            INCIDENT_SUMMARY_MAX_BUNDLES=limit)


if __name__ == "__main__":
    unittest.main()
