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
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))
LIMIT = 1024 * 1024


@unittest.skipUnless(PROMTOOL and shutil.which("git"), "Git and promtool are required for Action replay")
class ReplayStepSummaryTests(unittest.TestCase):
    def test_fitting_and_oversized_comparisons_publish_identical_verdicts(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            repo = work / "policy checkout"
            repo.mkdir()
            demo = ROOT / "demo"
            matrix = json.loads((demo / "incident.matrix.json").read_bytes())
            matrix["data"]["result"][0]["metric"]["route"] = "요청" * 2500
            (repo / "matrix.json").write_text(json.dumps(matrix), encoding="utf-8")
            subprocess.run([
                sys.executable, ROOT / "incident_to_promtool.py", "bundle", demo / "demo.json",
                "--matrix", repo / "matrix.json", "--rule-file", demo / "before.rules.yml",
                "--output", repo / "ledger.zip",
            ], check=True, capture_output=True)
            shutil.copyfile(demo / "before.rules.yml", repo / "rules.yml")
            shutil.copyfile(demo / "timing.policy.json", repo / "timing.json")
            for args in (["init", "-q"], ["add", "ledger.zip", "rules.yml", "timing.json"], ["commit", "-qm", "Baseline"]):
                subprocess.run([
                    "git", "-C", repo, "-c", "user.name=Tests", "-c", "user.email=test@example.invalid",
                    "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={os.devnull}", *args,
                ], check=True, capture_output=True)
            commit = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"], text=True).strip()
            for compact in (False, True):
                with self.subTest(compact=compact):
                    runner = work / f"runner {compact}"
                    runner.mkdir()
                    summary, outputs = runner / "summary", runner / "outputs"
                    prior = b" " * (LIMIT - 3000) if compact else b""
                    summary.write_bytes(prior)
                    env = {key: value for key, value in os.environ.items() if not key.startswith("INCIDENT_")}
                    env.update(
                        RUNNER_TEMP=str(runner), GITHUB_WORKSPACE=str(repo), GITHUB_OUTPUT=str(outputs),
                        GITHUB_STEP_SUMMARY=str(summary), INCIDENT_REPO_PATH=".", INCIDENT_ACTION_PATH=str(ROOT),
                        INCIDENT_BUNDLE="ledger.zip", INCIDENT_GATE="regressions", INCIDENT_RULE_FORMAT="prometheus",
                        INCIDENT_RULE_FILES="rules.yml", INCIDENT_BEFORE_REF="HEAD", INCIDENT_AFTER_REF="HEAD",
                        INCIDENT_TIMELINE_POLICY="timing.json", INCIDENT_BUNDLE_MAX_GAP="29s", INCIDENT_PROMTOOL_PATH=PROMTOOL,
                    )
                    run = subprocess.run(["bash", ROOT / "scripts/replay-action.sh"], env=env, capture_output=True, text=True)
                    self.assertEqual(run.returncode, 1, run.stderr)
                    values = dict(line.split("=", 1) for line in outputs.read_text().splitlines())
                    self.assertEqual((values["newly-failed"], values["timeline-passed"], values["bundle-coverage-passed"]),
                                     ("0", "false", "false"))
                    complete = Path(values["report-path"]).read_bytes()
                    self.assertGreater(len(complete), 3000)
                    report = json.loads(Path(values["json-report-path"]).read_bytes())
                    self.assertTrue(report["gate"]["passed"])
                    self.assertFalse(report["timeline_policy"]["passed"])
                    self.assertFalse(report["bundle_coverage"]["passed"])
                    self.assertTrue(ElementTree.parse(values["junit-report-path"]).findall(".//failure"))
                    body = summary.read_bytes()
                    if not compact:
                        self.assertEqual(body, complete)
                        continue
                    self.assertTrue(body.startswith(prior))
                    self.assertLessEqual(len(body), LIMIT)
                    preview = body[len(prior):].decode("utf-8")
                    for expected in ("1/2", "0 newly failed", "1 still failing", "(regressions) **Passed**",
                                     "Timing policy **Failed**", "Bundle sample coverage **Failed**", commit,
                                     "PaymentErrorsHigh", "ledger.zip", "29s", "fire by 420s", "report-path",
                                     "replay-script-path"):
                        self.assertIn(expected, preview)
