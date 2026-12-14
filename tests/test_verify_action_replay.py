import importlib.util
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
ACTION = ROOT / "verify-bundle"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))


@unittest.skipUnless(shutil.which("git"), "needs Git")
class VerifyActionReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.repo = Path(temp.name)
        demo = ROOT / "demo"
        for name, rule in (("pass.zip", "after.rules.yml"), ("late.zip", "before.rules.yml")):
            subprocess.run([
                sys.executable, ROOT / "incident_to_promtool.py", "bundle", demo / "demo.json",
                "--matrix", demo / "incident.matrix.json", "--rule-file", demo / rule, "--output", cls.repo / name,
            ], check=True, capture_output=True, timeout=30)
        for args in (["init", "--quiet"], ["add", "."], ["commit", "-qm", "Archive payment checks"]):
            subprocess.run([
                "git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={os.devnull}", *args,
            ], cwd=cls.repo, check=True, capture_output=True, timeout=30)
        # Neither the working ZIP nor the current checkout's rules should affect replay.
        (cls.repo / "late.zip").unlink()
        (cls.repo / "git").symlink_to(Path(shutil.which("git")).resolve())
        cls.bin = cls.repo / "local tools"
        if PROMTOOL:
            cls.bin.mkdir()
            (cls.bin / "promtool").symlink_to(Path(PROMTOOL).resolve())

    def action(self, status, **inputs):
        with tempfile.TemporaryDirectory() as work:
            output, summary = Path(work) / "output", Path(work) / "summary"
            env = {key: value for key, value in os.environ.items() if not key.startswith("INCIDENT_")}
            # Use a Git-only PATH for the default and custom executable tests.
            path = str(self.repo)
            if inputs.get("INCIDENT_REPLAY") == "true" and not inputs.get("INCIDENT_PROMTOOL_PATH"):
                path += os.pathsep + str(self.bin)
            env.update(GITHUB_WORKSPACE=str(self.repo), RUNNER_TEMP=work, GITHUB_OUTPUT=str(output),
                       GITHUB_STEP_SUMMARY=str(summary), PATH=path, INCIDENT_BUNDLES="late.zip")
            env.update(inputs)
            result = subprocess.run([sys.executable, "-I", ACTION / "run.py"], cwd=self.repo, env=env,
                                    text=True, capture_output=True, timeout=30)
            self.assertEqual(result.returncode, status, result.stdout + result.stderr)
            if status == 2:
                self.assertEqual(list(Path(work).iterdir()), [])
                return result.stderr
            values = dict(line.split("=", 1) for line in output.read_text().splitlines())
            self.assertEqual(values["passed"], str(status == 0).lower())
            machine = Path(values["json-report-path"]).read_text(encoding="utf-8")
            junit = Path(values["junit-report-path"]).read_text(encoding="utf-8")
            full = Path(values["report-path"]).read_text(encoding="utf-8")
            preview = summary.read_text(encoding="utf-8")
            for text in (full, machine, junit, preview, result.stdout, result.stderr):
                self.assertNotIn("Payment service is returning HTTP 500 responses", text)
            return result.stdout, json.loads(machine), ElementTree.fromstring(junit), preview

    @unittest.skipUnless(importlib.util.find_spec("yaml"), "needs PyYAML")
    def test_replay_is_opt_in_and_wired_to_the_isolated_runner(self):
        import yaml

        metadata = yaml.safe_load((ACTION / "action.yml").read_bytes())
        self.assertEqual(metadata["inputs"]["replay"]["default"], "false")
        env = metadata["runs"]["steps"][0]["env"]
        self.assertEqual(env["INCIDENT_REPLAY"], "${{ inputs.replay }}")
        self.assertEqual(env["INCIDENT_PROMTOOL_PATH"], "${{ inputs.promtool-path }}")

    def test_replay_requires_explicit_opt_in(self):
        _, report, _, _ = self.action(0)
        self.assertNotIn("replay", report["bundles"][0])
        self.assertIn("replay", self.action(2, INCIDENT_REPLAY="maybe"))
        self.assertIn("promtool-path", self.action(2, INCIDENT_PROMTOOL_PATH="custom/promtool"))

    def test_replay_needs_the_executable_only_when_bundles_are_selected(self):
        inputs = {"INCIDENT_REPLAY": "true", "INCIDENT_PROMTOOL_PATH": "missing/promtool"}
        self.assertIn("promtool executable not found", self.action(2, **inputs))
        _, report, _, _ = self.action(
            0, INCIDENT_BUNDLES="", INCIDENT_BUNDLE_DIR=".", INCIDENT_CHANGED_SINCE="HEAD", **inputs,
        )
        self.assertEqual(report["bundles"], [])

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_path_lookup_replays_committed_rules_and_annotates_only_the_mismatch(self):
        log, report, junit, preview = self.action(
            1, INCIDENT_REPLAY="true", INCIDENT_BUNDLES="pass.zip\nlate.zip", INCIDENT_SUMMARY_MAX_BUNDLES="1",
        )
        self.assertIn("late.zip", preview)
        self.assertNotIn("pass.zip", preview)
        self.assertIn("PaymentErrorsHigh", preview)
        first, second = report["bundles"]
        self.assertEqual([first["status"], second["status"]], ["passed", "replay_failed"])
        self.assertEqual([first["replay"]["matched"], second["replay"]["matched"]], [2, 1])
        self.assertEqual(report["summary"]["replay_failed"], 1)
        self.assertEqual(junit.find("testsuite[@name='Bundle replay']").get("failures"), "1")
        annotation, = [line for line in log.splitlines() if line.startswith("::error ")]
        self.assertIn("title=Bundle replay failed,file=late.zip", annotation)
        self.assertIn("PaymentErrorsHigh", annotation)

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_one_annotation_covers_both_failures_with_a_custom_executable(self):
        log, report, junit, _ = self.action(
            1, INCIDENT_REPLAY="true", INCIDENT_BUNDLE_MAX_GAP="29s", INCIDENT_PROMTOOL_PATH="local tools/promtool",
        )
        self.assertEqual(report["summary"]["coverage_and_replay_failed"], 1)
        self.assertEqual(junit.get("failures"), "2")
        annotation, = [line for line in log.splitlines() if line.startswith("::error ")]
        for detail in ("title=Bundle coverage and replay failed", "file=late.zip", "29s", "PaymentErrorsHigh"):
            self.assertIn(detail, annotation)


if __name__ == "__main__":
    unittest.main()
