import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import venv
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

    def check(self, *, python=None, **changes):
        self.outputs.write_text("", encoding="utf-8")
        env = dict(os.environ, RUNNER_TEMP=str(self.runner), GITHUB_OUTPUT=str(self.outputs),
                   GITHUB_STEP_SUMMARY=str(self.summary), INCIDENT_ARCHIVE=self.archive,
                   INCIDENT_CANDIDATE=self.candidate, PATH="",
                   INCIDENT_RULES=f"{self.first}\r\n\r\n{self.second}\r\n")
        env.pop("INCIDENT_EXPECT", None)
        env.pop("INCIDENT_RULE_FORMAT", None)
        result = subprocess.run([python or sys.executable, "-I", ACTION], cwd=self.root, env={**env, **changes},
                                capture_output=True, text=True, timeout=45)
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
                        {"INCIDENT_CANDIDATE": ""}, {"INCIDENT_EXPECT": "anything"}, {"INCIDENT_RULE_FORMAT": "helm"}):
            with self.subTest(invalid=invalid):
                result, outputs = self.check(**invalid)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(outputs, {})
                self.assertEqual(list(self.runner.iterdir()), [])
                self.assertFalse(self.summary.exists())

    def isolated_python(self):
        directory = self.root / "active venv"
        venv.EnvBuilder(with_pip=False, symlinks=os.name != "nt").create(directory)
        return directory / ("Scripts/python.exe" if os.name == "nt" else "bin/python")

    @unittest.skipUnless(importlib.util.find_spec("yaml"), "PyYAML is required to prepare the offline runner venv")
    def test_kubernetes_uses_preinstalled_venv_offline_and_preserves_manifest_order(self):
        import yaml

        if yaml.__version__.split(".")[0] != "6":
            self.skipTest("the offline runner venv requires PyYAML 6")
        python = self.isolated_python()
        location = subprocess.check_output([python, "-I", "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"],
                                           text=True).strip()
        shutil.copytree(Path(yaml.__file__).parent, Path(location) / "yaml", ignore=shutil.ignore_patterns("__pycache__"))
        # A caller checkout on PYTHONPATH or the working directory cannot supply the parser.
        (self.root / "yaml.py").write_text("raise RuntimeError('imported caller YAML')", encoding="utf-8")
        archive = self.root / "--operator archive.zip"
        native = []
        for name, filename in (("one", self.root / self.first), ("two", self.second)):
            group = {"name": name, "rules": [{"record": "queue_depth", "expr": "vector(1)"}]}
            filename.write_text(json.dumps({"apiVersion": "monitoring.coreos.com/v1", "kind": "PrometheusRule",
                                            "metadata": {"name": name}, "spec": {"groups": [group]}}), encoding="utf-8")
            native.append(f"groups:\n- name: {name}\n  rules:\n  - record: queue_depth\n    expr: vector(1)\n".encode())
        with ZipFile(archive, "w") as bundle:
            writer = PassingRulesWriter(bundle)
            writer.add_baseline([b"old one", b"old two"])
            writer.add(self.candidate, native)
            writer.finish("strict")
        settings = dict(INCIDENT_RULE_FORMAT="kubernetes", INCIDENT_ARCHIVE=archive.name,
                        INCIDENT_EXPECT="candidate", PIP_NO_INDEX="1", PYTHONPATH=str(self.root))
        result, outputs = self.check(python=python, **settings)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((outputs["status"], outputs["passed"]), ("candidate", "true"))
        report = json.loads(Path(outputs["report-path"]).read_bytes())
        self.assertEqual(report["rule_format"], "kubernetes")
        self.assertEqual([row["path"] for row in report["files"]], [self.first, str(self.second)])
        self.assertEqual([row["resource"]["name"] for row in report["files"]], ["one", "two"])
        self.assertFalse((self.root / "sentinel").exists())
        self.second.write_text(self.second.read_text().replace("vector(1)", "vector(2)"), encoding="utf-8")
        changed, drift = self.check(python=python, **settings)
        self.assertEqual(changed.returncode, 1, changed.stderr)
        self.assertEqual((drift["status"], drift["passed"]), ("drifted", "false"))
        (self.root / self.first).write_text("apiVersion: v1\nkind: ConfigMap\n", encoding="utf-8")
        self.second.write_text("apiVersion: v1\nkind: List\nitems: []\n", encoding="utf-8")
        removed, deletion = self.check(python=python, **settings)
        self.assertEqual(removed.returncode, 1, removed.stderr)
        self.assertEqual((deletion["status"], deletion["passed"]), ("drifted", "false"))
        report = json.loads(Path(deletion["report-path"]).read_bytes())
        self.assertEqual(report["manifests_without_rules"], [self.first, str(self.second)])
        self.assertEqual([(row["path"], row["current_sha256"], row["match"]) for row in report["files"]],
                         [(None, None, "neither")] * 2)
        previous_summary = self.summary.read_bytes()
        self.second.write_text("spec: [invalid", encoding="utf-8")
        failed, invalid = self.check(python=python, **settings)
        self.assertEqual(failed.returncode, 2)
        self.assertIn("invalid Kubernetes YAML", failed.stderr)
        self.assertEqual(invalid, {})
        self.assertEqual(self.summary.read_bytes(), previous_summary)
        self.assertEqual(set(self.runner.iterdir()), {Path(result["report-path"]) for result in (outputs, drift, deletion)})

    def test_missing_parser_on_offline_runner_has_setup_diagnostic_and_cleans_temporary_environment(self):
        python = self.isolated_python()
        result, outputs = self.check(python=python, INCIDENT_RULE_FORMAT="kubernetes", PIP_NO_INDEX="1",
                                     PIP_FIND_LINKS="", PIP_CONFIG_FILE=os.devnull)
        self.assertEqual(result.returncode, 2)
        self.assertIn("Kubernetes rule checks require PyYAML 6", result.stderr)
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
