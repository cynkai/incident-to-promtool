import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "incident_to_promtool.py"
DEMO = ROOT / "demo"
DIRECTORY = "incident [a]"
FIRST = DIRECTORY + "/.hidden.ZiP"
NESTED = DIRECTORY + "/service reports"
OLD = NESTED + "/-payment\nalert.ZIP"
NEW = NESTED + "/결제.zip"
LINK = DIRECTORY + "/archive link.zip"
OUTSIDE = "incident a/outside.zip"
POLICY = "service policy.json"


@unittest.skipUnless(shutil.which("git"), "Git is required for directory discovery")
class VerifyBundleDirectoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.workspace = Path(temp.name)
        cls.repo = cls.workspace / "source repository"
        cls.repo.mkdir()
        cls.git("init", "--quiet")
        for folder in (NESTED, "incident a", "notes"):
            (cls.repo / folder).mkdir(parents=True)
        subprocess.run([
            sys.executable, CLI, "bundle", DEMO / "demo.json", "--matrix", DEMO / "incident.matrix.json",
            "--output", cls.repo / FIRST,
        ], capture_output=True, check=True, timeout=30)
        for path in (OLD, OUTSIDE):
            shutil.copyfile(cls.repo / FIRST, cls.repo / path)
        (cls.repo / LINK).symlink_to(Path(FIRST).name)
        (cls.repo / DIRECTORY / "linked directory").symlink_to("../incident a", target_is_directory=True)
        (cls.repo / "notes/readme").write_text("No bundles here.\n", encoding="utf-8")
        (cls.repo / DIRECTORY / "ignored.zip.bak").touch()
        if os.name == "posix":
            (cls.repo / DIRECTORY / os.fsdecode(b"\xff-not-a-bundle.txt")).touch()
        cls.git("add", "-A")
        cls.git("commit", "--quiet", "-m", "First inventory")
        cls.base = cls.git("rev-parse", "HEAD").strip()

        shutil.copyfile(cls.repo / FIRST, cls.repo / NEW)
        (cls.repo / POLICY).write_text(json.dumps({"schema_version": 1, "checks": [
            {"source": NEW, "max_gap": "29s"}, {"source": OLD, "max_gap": "30s"},
        ]}), encoding="utf-8")
        cls.git("add", "-A")
        cls.git("update-index", "--add", "--cacheinfo", f"160000,{cls.base},{DIRECTORY}/submodule.zip")
        cls.git("commit", "--quiet", "-m", "Add a second service bundle and coverage policy")
        cls.head = cls.git("rev-parse", "HEAD").strip()

        (cls.repo / FIRST).unlink()
        (cls.repo / OLD).write_bytes(b"staged replacement")
        cls.git("add", "--", OLD)
        (cls.repo / POLICY).write_bytes(b"invalid working policy")
        (cls.repo / NESTED / "untracked.zip").write_bytes(b"untracked archive")

    @classmethod
    def git(cls, *args):
        return subprocess.check_output([
            "git", "--literal-pathspecs", "-C", cls.repo, "-c", "user.name=Integration Test", "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={os.devnull}", *args,
        ], text=True, stderr=subprocess.PIPE, timeout=30)

    def verify(self, *args, status, cwd=None):
        result = subprocess.run([sys.executable, CLI, "verify-bundle", "--format", "json", *args],
                                cwd=cwd or self.workspace, text=True, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        return result

    def test_directory_at_head_includes_only_matching_committed_files_in_git_byte_order(self):
        for directory, extra in ((DIRECTORY + "/", []), (".", [OUTSIDE])):
            with self.subTest(directory=directory):
                result = self.verify("--bundle-dir", directory, cwd=self.repo / NESTED, status=2)
                report = json.loads(result.stdout)
                expected_paths = sorted([FIRST, OLD, NEW, LINK, *extra], key=str.encode)
                self.assertEqual(report["selection"], {"directory": directory.rstrip("/"), "available": len(expected_paths)})
                self.assertEqual(report["bundle_commit"], self.head)
                self.assertEqual([item["bundle_path"] for item in report["bundles"]], expected_paths)
                self.assertEqual(report["summary"], {
                    "total": len(expected_paths), "passed": len(expected_paths) - 1, "coverage_failed": 0, "errors": 1,
                })
                error, = [item for item in report["bundles"] if item["status"] == "error"]
                self.assertEqual(error["bundle_path"], LINK)
                self.assertIn("regular file", error["error"])

    def test_one_discovered_zip_still_has_a_batch_report_at_the_pinned_revision(self):
        result = self.verify("--repo", self.repo, "--bundle-ref", "HEAD^", "--bundle-dir", NESTED,
                             "--max-gap", "30s", status=0)
        report = json.loads(result.stdout)
        self.assertEqual(report["selection"], {"directory": NESTED, "available": 1})
        self.assertEqual(report["bundle_commit"], self.base)
        row, = report["bundles"]
        self.assertEqual((row["bundle_path"], row["status"]), (OLD, "passed"))
        self.assertEqual(row["coverage"]["gate"], {"max_gap_ms": 30_000, "passed": True})

    def test_policy_matches_discovered_paths_in_the_candidate_commit(self):
        result = self.verify("--repo", self.repo, "--bundle-dir", NESTED, "--bundle-coverage-policy", POLICY, status=1)
        report = json.loads(result.stdout)
        self.assertEqual(report["policy"]["commit"], self.head)
        self.assertEqual(report["summary"], {"total": 2, "passed": 1, "coverage_failed": 1, "errors": 0})
        self.assertEqual([(item["bundle_path"], item["status"]) for item in report["bundles"]],
                         [(OLD, "passed"), (NEW, "coverage_failed")])

    def test_invalid_selections_fail_before_publishing_reports(self):
        machine, junit = self.workspace / "failed.json", self.workspace / "failed.xml"
        cases = [
            ("--bundle-dir", directory) for directory in
            ("missing", "notes", FIRST, DIRECTORY + "/linked directory", str(self.repo / NESTED),
             DIRECTORY + "/../" + NESTED, "C:/incidents", "incidents\\service", "")
        ]
        cases += [("--bundle-dir", NESTED, OLD), ("--bundle-dir", NESTED, "--bundle-ref", "missing-revision")]
        for args in cases:
            with self.subTest(args=args):
                result = self.verify("--repo", self.repo, "--json-report", machine, "--junit-report", junit,
                                     *args, status=2)
                self.assertEqual(result.stdout, "")
                self.assertIn("error:", result.stderr)
                self.assertFalse(machine.exists())
                self.assertFalse(junit.exists())


if __name__ == "__main__":
    unittest.main()
