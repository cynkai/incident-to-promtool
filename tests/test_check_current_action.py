import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile

from candidate_archive import PassingRulesWriter


ACTION = Path(__file__).resolve().parents[1] / "check-current" / "run.py"


class CheckCurrentActionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.runner = self.root / "runner temp"
        self.runner.mkdir()
        self.archive = "--passing rules.zip"
        self.candidate = "--selected '$(touch sentinel)'"
        with ZipFile(self.root / self.archive, "w") as bundle:
            writer = PassingRulesWriter(bundle)
            writer.add_baseline([b"old one", b"old two"])
            writer.add(self.candidate, [b"new one", b"new two"])
            writer.add("identical", [b"old one", b"old two"])
            writer.finish("strict")
        self.first = "--first $(touch sentinel).yml"
        self.second = self.root / "second <rule>.yml"
        self.outputs = self.root / "GitHub outputs"
        self.summary = self.root / "GitHub step summary"

    def check(self, **changes):
        self.outputs.write_text("", encoding="utf-8")
        env = dict(os.environ, RUNNER_TEMP=str(self.runner), GITHUB_OUTPUT=str(self.outputs),
                   GITHUB_STEP_SUMMARY=str(self.summary), INCIDENT_ARCHIVE=self.archive, INCIDENT_CANDIDATE=self.candidate, PATH="",
                   INCIDENT_RULES=f"{self.first}\r\n\r\n{self.second}\r\n")
        env.pop("INCIDENT_EXPECT", None)
        result = subprocess.run([sys.executable, "-I", ACTION], cwd=self.root, env={**env, **changes},
                                capture_output=True, text=True, timeout=15)
        outputs = dict(line.split("=", 1) for line in self.outputs.read_text().splitlines())
        return result, outputs

    def test_reports_all_completed_verdicts_preserving_rule_order_and_literal_paths(self):
        cases = [
            (b"old one", b"old two", "baseline", 0, {}),
            (b"new one", b"new two", "candidate", 0, {"INCIDENT_EXPECT": "candidate"}),
            (b"old one", b"old two", "unchanged", 0, {"INCIDENT_CANDIDATE": "identical"}),
            (b"new one", b"old two", "partial", 1, {}),
            (b"new one", b"unrecorded", "drifted", 1, {}),
            (b"old one", b"old two", "baseline", 1, {"INCIDENT_EXPECT": "candidate"}),
        ]
        paths = set()
        for first, second, status, code, options in cases:
            with self.subTest(status=status, expected_code=code):
                (self.root / self.first).write_bytes(first)
                self.second.write_bytes(second)
                result, outputs = self.check(**options)
                self.assertEqual(result.returncode, code, result.stderr)
                path = Path(outputs["report-path"])
                self.assertEqual(path.parent, self.runner)
                self.assertNotIn(path, paths)
                paths.add(path)
                self.assertEqual((outputs["status"], outputs["passed"]), (status, str(code == 0).lower()))
                report = json.loads(path.read_bytes())
                self.assertEqual((report["status"], report["passed"]), (status, code == 0))
                self.assertEqual([entry["path"] for entry in report["files"]], [self.first, str(self.second)])
                if status == "drifted":
                    self.assertIn("Expected either. Current state drifted. Check failed.", result.stdout)
                    summary = self.summary.read_text()
                    self.assertIn("Current state <code>drifted</code>", summary)
                    self.assertIn("second &#60;rule&#62;.yml</code> | **neither**", summary)
                    self.assertNotIn("second <rule>", summary)
        self.assertFalse((self.root / "sentinel").exists())
        self.assertEqual(set(self.runner.iterdir()), paths)

    def test_invalid_or_ambiguous_inputs_publish_no_outputs_and_leave_no_report(self):
        for invalid in ({"INCIDENT_ARCHIVE": ""}, {"INCIDENT_RULES": " \r\n"}, {"INCIDENT_RULES": "missing.yml"},
                        {"INCIDENT_CANDIDATE": ""}, {"INCIDENT_EXPECT": "anything"}):
            with self.subTest(invalid=invalid):
                result, outputs = self.check(**invalid)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(outputs, {})
                self.assertEqual(list(self.runner.iterdir()), [])
                self.assertFalse(self.summary.exists())

    def test_compact_summary_keeps_the_verdict_and_preserves_the_per_file_report(self):
        (self.root / self.first).write_bytes(b"old one")
        self.second.write_bytes(b"unrecorded")
        prefix = b"x" * (900 * 1024 - 128)
        self.summary.write_bytes(prefix)
        result, outputs = self.check()
        self.assertEqual(result.returncode, 1, result.stderr)
        summary = self.summary.read_bytes()
        self.assertTrue(summary.startswith(prefix))
        self.assertLessEqual(len(summary), 900 * 1024)
        self.assertIn(b"drifted", summary[len(prefix):])
        self.assertIn(b"report-path", summary[len(prefix):])
        report = json.loads(Path(outputs["report-path"]).read_bytes())
        self.assertEqual([row["match"] for row in report["files"]], ["baseline", "neither"])
