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
CLI = ROOT / "incident_to_promtool.py"
DEMO = ROOT / "demo"
POLICY = "policy.json"
FIRST = "incidents/a.zip"
SECOND = "incidents/b.zip"


@unittest.skipUnless(shutil.which("git"), "Git is required for changed bundle verification")
class VerifyChangedBundlesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as directory:
            bundle = Path(directory) / "payment.zip"
            subprocess.run([
                sys.executable, CLI, "bundle", DEMO / "demo.json", "--matrix", DEMO / "incident.matrix.json",
                "--output", bundle,
            ], check=True, capture_output=True, timeout=30)
            cls.archive = bundle.read_bytes()

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)
        self.repo = self.work / "incident repository"
        self.repo.mkdir()
        self.git("init", "--quiet")
        (self.repo / "incidents").mkdir()

    def git(self, *args):
        return subprocess.check_output([
            "git", "-C", self.repo, "-c", "user.name=Integration Test", "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={os.devnull}", *args,
        ], stderr=subprocess.PIPE, text=True, timeout=30).strip()

    def commit(self, message, executable=None):
        self.git("add", "-A")
        if executable:
            self.git("update-index", "--chmod=+x", "--", executable)
        self.git("commit", "--quiet", "-m", message)
        return self.git("rev-parse", "HEAD")

    def policy(self, *checks):
        (self.repo / POLICY).write_text(json.dumps({
            "schema_version": 1, "checks": [{"source": path, "max_gap": gap} for path, gap in checks],
        }), encoding="utf-8")

    def verify(self, *args, status=0):
        result = subprocess.run([sys.executable, CLI, "verify-bundle", "--repo", self.repo, "--format", "json", *args],
                                cwd=self.work, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        return result

    def since(self, base, *args, status=0):
        return json.loads(self.verify("--bundle-dir", "incidents", "--changed-since", base, *args, status=status).stdout)

    def test_add_edit_executable_bit_and_rename_use_only_candidate_paths(self):
        for name in ("unchanged", "gone", "old name", "mode", "modified"):
            (self.repo / f"incidents/{name}.zip").write_bytes(self.archive)
        base = self.commit("Initial incident inventory")
        (self.repo / "incidents/gone.zip").unlink()
        (self.repo / "incidents/old name.zip").rename(self.repo / "incidents/new name.zip")
        (self.repo / "incidents/added.zip").write_bytes(self.archive)
        (self.repo / "incidents/modified.zip").write_bytes(b"unreadable candidate ZIP")
        head = self.commit("Update incident inventory", executable="incidents/mode.zip")
        (self.repo / "incidents/modified.zip").write_bytes(self.archive)
        report = self.since(base, "--max-gap", "30s", status=2)

        self.assertEqual(report["bundle_commit"], head)
        self.assertEqual(report["selection"], {"directory": "incidents", "available": 5, "base_commit": base})
        self.assertEqual(report["summary"], {"total": 4, "passed": 3, "coverage_failed": 0, "errors": 1})
        self.assertEqual([(r["bundle_path"], r["status"]) for r in report["bundles"]], [
            ("incidents/added.zip", "passed"), ("incidents/mode.zip", "passed"),
            ("incidents/modified.zip", "error"), ("incidents/new name.zip", "passed"),
        ])

    def test_added_directory_and_policy_changes_recheck_full_candidate(self):
        (self.repo / "README").write_text("Inventory", encoding="utf-8")
        before_directory = self.commit("Start empty")
        for path in (FIRST, SECOND):
            (self.repo / path).write_bytes(self.archive)
        before_policy = self.commit("Add incident directory")
        self.policy((FIRST, "30s"), (SECOND, "30s"))
        before_tightening = self.commit("Add coverage policy outside incident directory")
        self.policy((FIRST, "30s"), (SECOND, "29s"))
        head = self.commit("Tighten one coverage limit")

        fresh = self.since(before_directory, "--bundle-ref", before_policy)
        self.assertEqual([row["bundle_path"] for row in fresh["bundles"]], [FIRST, SECOND])
        for base, candidate, status, second_status in (
            (before_policy, before_tightening, 0, "passed"), (before_tightening, head, 1, "coverage_failed"),
        ):
            with self.subTest(base=base):
                report = self.since(base, "--bundle-ref", candidate, "--bundle-coverage-policy", POLICY, status=status)
                self.assertEqual(report["selection"], {
                    "directory": "incidents", "available": 2, "base_commit": base, "policy_changed": True,
                })
                self.assertEqual(report["policy"]["commit"], candidate)
                self.assertEqual([(row["bundle_path"], row["status"]) for row in report["bundles"]],
                                 [(FIRST, "passed"), (SECOND, second_status)])

    def test_changed_since_compares_the_two_named_trees_on_diverged_branches(self):
        (self.repo / FIRST).write_bytes(self.archive)
        common = self.commit("Shared archive")
        (self.repo / FIRST).write_bytes(b"changed only on the base branch")
        base = self.commit("Base branch changes archive")
        self.git("checkout", "--quiet", "--detach", common)
        (self.repo / "notes.txt").write_text("Unrelated candidate change", encoding="utf-8")
        candidate = self.commit("Candidate branch keeps the shared archive")

        report = self.since(base)
        self.assertEqual(report["bundle_commit"], candidate)
        self.assertEqual(report["selection"]["base_commit"], base)
        self.assertEqual([(row["bundle_path"], row["status"]) for row in report["bundles"]], [(FIRST, "passed")])

    def test_unchanged_policy_is_mapped_before_filtering_and_empty_diff_has_reports(self):
        (self.repo / FIRST).write_bytes(self.archive)
        (self.repo / SECOND).write_bytes(b"pending capture")
        self.policy((SECOND, "30s"), (FIRST, "29s"))
        base = self.commit("Initial policy and captures")
        (self.repo / SECOND).write_bytes(self.archive)
        checked = self.commit("Replace pending capture")
        (self.repo / "unrelated.zip").write_bytes(b"new file outside selected directory")
        head = self.commit("Unrelated change")

        report = self.since(base, "--bundle-coverage-policy", POLICY)
        self.assertFalse(report["selection"]["policy_changed"])
        row, = report["bundles"]
        self.assertEqual((row["bundle_path"], row["coverage"]["gate"]["max_gap_ms"]), (SECOND, 30_000))
        for i, options in enumerate((("--bundle-coverage-policy", POLICY), ("--max-gap", "1s"))):
            with self.subTest(options=options):
                machine, xml = self.work / f"result-{i}.json", self.work / f"result-{i}.xml"
                empty = self.since(checked, *options, "--json-report", machine, "--junit-report", xml)
                self.assertTrue(empty["passed"])
                self.assertEqual(empty["bundle_commit"], head)
                self.assertEqual(empty["selection"]["available"], 2)
                self.assertEqual(empty["summary"], {"total": 0, "passed": 0, "coverage_failed": 0, "errors": 0})
                self.assertEqual(empty["bundles"], [])
                self.assertEqual(json.loads(machine.read_bytes()), empty)
                junit = ElementTree.parse(xml).getroot()
                self.assertEqual(junit.get("tests"), "0")
                self.assertEqual(junit.findall(".//testcase"), [])

    def test_stale_policy_is_rejected_even_if_uncovered_archive_would_be_skipped(self):
        (self.repo / FIRST).write_bytes(self.archive)
        (self.repo / SECOND).write_bytes(b"pending capture")
        self.policy((SECOND, "30s"))
        base = self.commit("Incomplete policy")
        (self.repo / SECOND).write_bytes(self.archive)
        head = self.commit("Replace the covered capture")
        machine, xml = self.work / "report.json", self.work / "report.xml"
        for ref in (base, head):
            with self.subTest(ref=ref):
                result = self.verify("--bundle-dir", "incidents", "--changed-since", ref,
                                     "--bundle-coverage-policy", POLICY, "--json-report", machine, "--junit-report", xml,
                                     status=2)
                self.assertIn(FIRST, result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertFalse(machine.exists())
                self.assertFalse(xml.exists())

    def test_invalid_base_empty_candidate_and_changed_since_without_directory_are_errors(self):
        (self.repo / FIRST).write_bytes(self.archive)
        base = self.commit("One archive")
        (self.repo / FIRST).unlink()
        (self.repo / "incidents/notes.txt").write_text("No archives", encoding="utf-8")
        self.commit("Remove only archive")
        cases = (
            ("--changed-since", "unknown-ref", "--bundle-dir", "incidents", "--bundle-ref", base),
            ("--changed-since", base, "--bundle-dir", "incidents"),
            ("--changed-since", base, "--bundle-ref", base, FIRST),
        )
        for args in cases:
            with self.subTest(args=args):
                machine = self.work / "report.json"
                result = self.verify(*args, "--json-report", machine, status=2)
                self.assertEqual(result.stdout, "")
                self.assertTrue(result.stderr)
                self.assertFalse(machine.exists())


if __name__ == "__main__":
    unittest.main()
