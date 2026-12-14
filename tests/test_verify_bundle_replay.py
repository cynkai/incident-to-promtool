import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "incident_to_promtool.py"
DEMO = ROOT / "demo" / "churn"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))


class VerifyBundleReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.source = Path(directory.name)
        with TemporaryDirectory() as original:
            config = json.loads((DEMO / "demo.json").read_bytes())
            checks = config["expectations"]
            # The candidate switches pods twice between the demo's checkpoints.
            checks[2:2] = [{**checks[1], "at": f"{minute}m"} for minute in (2, 3)]
            path = Path(original) / "incident.json"
            path.write_text(json.dumps(config), encoding="utf-8")
            rule = Path(original) / "baseline.yml"
            for version in ("before", "after", "syntax"):
                if version == "syntax":
                    rule.write_text('groups:\n- name: checkout\n  rules:\n  - alert: QueueBacklog\n    expr: "1 >"\n',
                                    encoding="utf-8")
                else:
                    shutil.copyfile(DEMO / f"{version}.rules.yml", rule)
                subprocess.run([sys.executable, CLI, "bundle", path, "--matrix", DEMO / "incident.matrix.json",
                                "--rule-file", rule, "--output", cls.source / f"{version}.zip"],
                               capture_output=True, check=True, timeout=30)

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)
        for archive in self.source.glob("*.zip"):
            shutil.copyfile(archive, self.work / archive.name)

    def verify(self, *args, status=0):
        result = subprocess.run([sys.executable, CLI, "verify-bundle", *args], cwd=self.work,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        return result

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_integrity_can_pass_when_native_replay_disagrees(self):
        plain = self.verify("after.zip", "--format", "json")
        self.assertNotIn("replay", json.loads(plain.stdout))
        self.verify("before.zip", "--promtool", PROMTOOL, status=2)
        good = self.verify("before.zip", "--replay", "--promtool", PROMTOOL, "--format", "json")
        self.assertEqual(json.loads(good.stdout)["replay"], {
            "passed": True, "matched": 6, "total": 6, "mismatches": [],
        })

        result = self.verify("after.zip", "--replay", "--promtool", PROMTOOL, "--max-gap", "1m",
                             "--json-report", "report.json", "--junit-report", "report.xml", status=1)
        report = json.loads((self.work / "report.json").read_bytes())
        self.assertTrue(report["coverage"]["gate"]["passed"])
        self.assertEqual(report["replay"], {
            "passed": False, "matched": 4, "total": 6,
            "mismatches": [{"group": 1, "alertname": "QueueBacklog", "offset_ms": t} for t in (120000, 180000)],
        })
        xml = ElementTree.parse(self.work / "report.xml").getroot()
        self.assertEqual((xml.get("tests"), xml.get("failures"), xml.get("errors")), ("3", "1", "0"))
        failure = xml.find("./testsuite[@name='Bundle replay']/testcase/failure")
        self.assertIsNotNone(failure)
        for message in (result.stdout, failure.get("message")):
            self.assertIn("4/6", message)
            self.assertIn("QueueBacklog", message)
            self.assertIn("120s", message)
        self.assertNotIn("worker-", ElementTree.tostring(failure, encoding="unicode"))

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_broken_promql_is_an_execution_error_even_if_promtool_reports_a_failure(self):
        self.verify("syntax.zip")
        result = self.verify("syntax.zip", "before.zip", "--replay", "--promtool", PROMTOOL,
                             "--format", "json", status=2)
        report = json.loads(result.stdout)
        self.assertEqual(report["summary"]["errors"], 1)
        self.assertEqual([row["status"] for row in report["bundles"]], ["error", "passed"])

    def test_replay_never_starts_with_corrupt_members_or_external_rule_paths(self):
        marker = self.work / "started"
        tool = self.work / "promtool"
        tool.write_text(f"#!{sys.executable}\nfrom pathlib import Path\nPath({str(marker)!r}).touch()\n",
                        encoding="utf-8")
        tool.chmod(0o700)
        with ZipFile(self.work / "before.zip") as source:
            files = {name: source.read(name) for name in source.namelist()}
        with ZipFile(self.work / "corrupt.zip", "w") as archive:
            for name, data in files.items():
                archive.writestr(name, data + b"\n" if name == "coverage.json" else data)

        # All checksums can be valid even if the fixture references an external file.
        fixture = json.loads(files["incident.test.yml"])
        fixture["rule_files"] = [str(DEMO / "before.rules.yml")]
        files["incident.test.yml"] = json.dumps(fixture).encode()
        summary = json.loads(files["capture.json"])
        summary["fixture_sha256"] = hashlib.sha256(files["incident.test.yml"]).hexdigest()
        files["capture.json"] = json.dumps(summary).encode()
        manifest = json.loads(files["manifest.json"])
        for name in ("incident.test.yml", "capture.json"):
            manifest["files"][name] = hashlib.sha256(files[name]).hexdigest()
        files["manifest.json"] = json.dumps(manifest).encode()
        with ZipFile(self.work / "external.zip", "w") as archive:
            for name, data in files.items():
                archive.writestr(name, data)
        self.verify("external.zip")
        for path, message in (("corrupt.zip", "coverage.json"), ("external.zip", "rule_files")):
            with self.subTest(path=path):
                result = self.verify(path, "--replay", "--promtool", tool, status=2)
                self.assertIn(message, result.stderr)
                self.assertFalse(marker.exists())

    @unittest.skipUnless(PROMTOOL and shutil.which("git"), "needs promtool and git")
    def test_committed_batch_reports_separate_and_combined_failures(self):
        def git(*args):
            return subprocess.check_output([
                "git", "-c", "user.name=Integration Test", "-c", "user.email=test@example.invalid",
                "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={os.devnull}", *args,
            ], cwd=self.work, text=True, stderr=subprocess.PIPE, timeout=30).strip()

        paths = ["before.zip", "after.zip", "sparse.zip", "both.zip", "invalid.zip"]
        shutil.copyfile(self.work / paths[0], self.work / paths[2])
        shutil.copyfile(self.work / paths[1], self.work / paths[3])
        (self.work / paths[4]).write_bytes(b"invalid archive")
        policy = {"schema_version": 1, "checks": [
            {"source": name, "max_gap": "59s" if name in paths[2:4] else "60s"} for name in paths
        ]}
        (self.work / "policy.json").write_text(json.dumps(policy), encoding="utf-8")
        git("init", "-q")
        git("add", "--", *paths, "policy.json")
        git("commit", "-qm", "Save incident bundles")
        for path in self.work.glob("*.zip"):
            path.unlink()
        result = self.verify(*paths, "--bundle-ref", "HEAD", "--bundle-coverage-policy", "policy.json",
                             "--replay", "--promtool", PROMTOOL, "--format", "json",
                             "--junit-report", "all.xml", status=2)
        report = json.loads(result.stdout)
        self.assertEqual(report["bundle_commit"], git("rev-parse", "HEAD"))
        self.assertFalse(report["passed"])
        self.assertEqual(report["summary"], {"total": 5, "passed": 1, "replay_failed": 1,
                                             "coverage_failed": 1, "coverage_and_replay_failed": 1, "errors": 1})
        self.assertEqual([row["status"] for row in report["bundles"]], [
            "passed", "replay_failed", "coverage_failed", "coverage_and_replay_failed", "error",
        ])
        self.assertNotIn("replay", report["bundles"][-1])
        xml = ElementTree.parse(self.work / "all.xml").getroot()
        self.assertEqual((xml.get("tests"), xml.get("failures"), xml.get("errors")), ("13", "4", "1"))
        replay = xml.find("./testsuite[@name='Bundle replay']")
        self.assertEqual((replay.get("tests"), replay.get("failures")), ("4", "2"))
