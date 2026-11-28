import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "incident_to_promtool.py"
DEMO = ROOT / "demo"
DENSE = "captures/payment [complete].zip"
SPARSE = "captures/payment & sparse.zip"
TAMPERED = "captures/tampered matrix.zip"
NEW = "captures/added in candidate.zip"
BUNDLE_LINK = "captures/bundle symlink.zip"
SINGLE_POLICY = "policies/single coverage.json"
BATCH_POLICY = "policies/batch coverage.json"
NEW_POLICY = "policies/added in candidate.json"
INVALID_POLICY = "policies/malformed in baseline.json"
POLICY_LINK = "policies/policy symlink.json"
METRIC = "payment_http_requests_total"


def policy_bytes(*checks):
    return (json.dumps({"schema_version": 1, "checks": checks}, indent=2) + "\n").encode("utf-8")


class VerifyBundleGitIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        executable = shutil.which("git")
        if executable is None:
            raise unittest.SkipTest("Git is required for committed bundle verification")
        cls.git_executable = Path(executable).resolve()
        workspace = tempfile.TemporaryDirectory()
        cls.addClassCleanup(workspace.cleanup)
        cls.workspace = Path(workspace.name)
        cls.repo = cls.workspace / "repository with spaces"
        for directory in ("captures", "policies"):
            (cls.repo / directory).mkdir(parents=True)
        cls.git("init", "--quiet")

        original = DEMO / "incident.matrix.json"
        sparse = json.loads(original.read_bytes())
        del sparse["data"]["result"][0]["values"][2]
        sparse_matrix = cls.workspace / "one missing scrape.json"
        sparse_matrix.write_text(json.dumps(sparse), encoding="utf-8")
        for bundle, matrix in ((DENSE, original), (SPARSE, sparse_matrix)):
            result = cls.cli("bundle", DEMO / "demo.json", "--matrix", matrix, "--output", cls.repo / bundle)
            if result.returncode:
                raise AssertionError(f"Could not create {bundle}:\n{result.stdout}{result.stderr}")
        cls.dense_archive = (cls.repo / DENSE).read_bytes()
        with ZipFile(cls.repo / DENSE) as source, ZipFile(cls.repo / TAMPERED, "w") as target:
            cls.verified_files = sorted(json.loads(source.read("manifest.json"))["files"])
            for name in source.namelist():
                content = source.read(name)
                target.writestr(name, content + b"\n" if name == "incident.matrix.json" else content)
        (cls.repo / BUNDLE_LINK).symlink_to(Path(DENSE).name)

        cls.single_policy = policy_bytes({"max_gap": "30s", "required_metrics": [METRIC]})
        cls.batch_policy = policy_bytes(
            {"source": SPARSE, "max_gap": "45s"},
            {"source": TAMPERED, "required_metrics": [METRIC]},
            {"source": NEW, "required_metrics": [METRIC]},
            {"source": DENSE, "required_metrics": [METRIC]},
        )
        (cls.repo / SINGLE_POLICY).write_bytes(cls.single_policy)
        (cls.repo / BATCH_POLICY).write_bytes(cls.batch_policy)
        (cls.repo / INVALID_POLICY).write_bytes(b'{"schema_version":1,"checks":[')
        (cls.repo / POLICY_LINK).symlink_to(Path(SINGLE_POLICY).name)
        cls.git("add", "--", "captures", "policies")
        cls.git("commit", "--quiet", "-m", "Commit original bundles and coverage policies")
        cls.before = cls.git("rev-parse", "HEAD").strip()

        (cls.repo / DENSE).write_bytes(b"invalid candidate archive\n")
        for bundle in (NEW, SPARSE, TAMPERED):
            (cls.repo / bundle).write_bytes(cls.dense_archive)
        (cls.repo / SINGLE_POLICY).write_bytes(policy_bytes({"max_gap": "29s"}))
        (cls.repo / BATCH_POLICY).unlink()
        for policy in (NEW_POLICY, INVALID_POLICY):
            (cls.repo / policy).write_bytes(cls.single_policy)
        cls.git("add", "-A")
        cls.git("commit", "--quiet", "-m", "Change evidence and policies in candidate commit")

        (cls.repo / DENSE).write_bytes(b"different invalid staged archive\n")
        (cls.repo / SINGLE_POLICY).write_bytes(b"invalid staged policy\n")
        cls.git("add", "--", DENSE, SINGLE_POLICY)
        (cls.repo / DENSE).write_bytes(b"invalid working archive\n")
        (cls.repo / SINGLE_POLICY).write_bytes(b"invalid working policy\n")
        (cls.repo / BATCH_POLICY).write_bytes(b"invalid working batch policy\n")

    @classmethod
    def git(cls, *arguments):
        return subprocess.check_output(
            [
                cls.git_executable, "-C", cls.repo, "-c", "user.name=Integration Test",
                "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false",
                "-c", "core.symlinks=true", "-c", f"core.hooksPath={os.devnull}", *arguments,
            ], stderr=subprocess.PIPE, text=True, timeout=30,
        )

    @classmethod
    def cli(cls, *arguments, cwd=None, env=None):
        return subprocess.run(
            [sys.executable, CLI, *arguments], cwd=cwd or cls.workspace,
            env=env, capture_output=True, text=True, timeout=30,
        )

    def verify(self, *bundles, options=(), cwd=None, env=None):
        return self.cli("verify-bundle", "--format", "json", *options, "--", *bundles, cwd=cwd, env=env)

    def assert_exit(self, result, expected):
        self.assertEqual(result.returncode, expected, f"{result.stdout}\n{result.stderr}")

    def assert_error(self, result, diagnostic):
        self.assert_exit(result, 2)
        self.assertEqual(result.stdout, "")
        self.assertRegex(result.stderr, diagnostic)

    def origin(self, path, content):
        return {"path": path, "sha256": hashlib.sha256(content).hexdigest(), "commit": self.before}

    def repository_state(self):
        return (
            self.git("rev-parse", "HEAD"), self.git("status", "--porcelain=v1"),
            self.git("diff", "--binary"), self.git("diff", "--cached", "--binary"),
            (self.repo / DENSE).read_bytes(), (self.repo / SINGLE_POLICY).read_bytes(),
        )

    def test_single_report_reads_pinned_archive_and_policy_from_nested_directory(self):
        state = self.repository_state()
        plain = self.verify(DENSE, options=("--bundle-ref", "HEAD^"), cwd=self.repo / "captures")
        self.assert_exit(plain, 0)
        original = {
            "schema_version": 1, "bundle_path": DENSE, "verified_files": self.verified_files, "bundle_commit": self.before,
        }
        self.assertEqual(json.loads(plain.stdout), original)

        checked = self.verify(DENSE, options=(
            "--bundle-ref", self.before, "--repo", self.repo, "--bundle-coverage-policy", SINGLE_POLICY,
        ))
        self.assert_exit(checked, 0)
        report = json.loads(checked.stdout)
        coverage = report.pop("coverage")
        self.assertEqual(report, {**original, "policy": self.origin(SINGLE_POLICY, self.single_policy)})
        self.assertEqual(coverage["sample_count"], 21)
        self.assertEqual(coverage["gate"], {"max_gap_ms": 30_000, "passed": True})
        self.assertEqual(coverage["required_metrics"], {"names": [METRIC], "missing": [], "passed": True})
        self.assertEqual(self.repository_state(), state)

    def test_batch_resolves_once_and_reports_pinned_failures_and_successes(self):
        tools = self.workspace / "verification tools"
        tools.mkdir()
        resolutions, replay = tools / "resolved", tools / "promtool started"
        git = tools / "git"
        git.write_text(
            "#!/bin/sh\nfor argument in \"$@\"; do\n"
            "    if [ \"$argument\" = rev-parse ]; then\n"
            f"        printf '%s\\n' resolved >> {shlex.quote(str(resolutions))}\n"
            "    fi\n"
            f"done\nexec {shlex.quote(str(self.git_executable))} \"$@\"\n", encoding="utf-8",
        )
        promtool = tools / "promtool"
        promtool.write_text(f"#!/bin/sh\n: > {shlex.quote(str(replay))}\nexit 1\n", encoding="utf-8")
        for tool in (git, promtool):
            tool.chmod(0o700)

        paths = (NEW, DENSE, TAMPERED, SPARSE)
        result = self.verify(*paths, options=(
            "--bundle-ref", "HEAD^", "--repo", self.repo, "--bundle-coverage-policy", BATCH_POLICY,
        ), env={**os.environ, "PATH": str(tools)})
        self.assert_exit(result, 2)
        self.assertEqual(resolutions.read_text(encoding="utf-8").splitlines(), ["resolved"])
        self.assertFalse(replay.exists(), "Integrity and coverage verification do not run promtool")

        report = json.loads(result.stdout)
        self.assertEqual(report["schema_version"], 1)
        self.assertIs(report["passed"], False)
        self.assertEqual(report["summary"], {"total": 4, "passed": 1, "coverage_failed": 1, "errors": 2})
        self.assertEqual(report["bundle_commit"], self.before)
        self.assertEqual(report["policy"], self.origin(BATCH_POLICY, self.batch_policy))
        self.assertEqual([entry["bundle_path"] for entry in report["bundles"]], list(paths))
        absent, dense, tampered, sparse = report["bundles"]
        for entry, diagnostic in ((absent, r"(?i)not found|missing"), (tampered, r"(?i)matrix.*sha-?256|digest")):
            self.assertEqual(set(entry), {"bundle_path", "status", "error"})
            self.assertEqual(entry["status"], "error")
            self.assertRegex(entry["error"], diagnostic)
        self.assertEqual(dense["status"], "passed")
        self.assertEqual(dense["verified_files"], self.verified_files)
        self.assertIsNone(dense["coverage"]["gate"])
        self.assertEqual(dense["coverage"]["required_metrics"], {"names": [METRIC], "missing": [], "passed": True})
        self.assertEqual(sparse["status"], "coverage_failed")
        self.assertEqual(sparse["verified_files"], self.verified_files)
        self.assertEqual(sparse["coverage"]["gate"], {"max_gap_ms": 45_000, "passed": False})
        self.assertEqual(sparse["coverage"]["sample_count"], 20)

    def test_wrong_ref_and_missing_or_invalid_committed_evidence_are_single_input_errors(self):
        settings = (
            (DENSE, ("--bundle-ref", "missing-ref"), r"(?i)cannot resolve|missing-ref"),
            (DENSE, ("--bundle-ref", "HEAD"), r"(?i)zip|archive"),
            (NEW, ("--bundle-ref", "HEAD^"), r"(?i)not found|missing"),
            (TAMPERED, ("--bundle-ref", "HEAD^"), r"(?i)matrix.*sha-?256|digest"),
            (DENSE, ("--bundle-ref", "HEAD^", "--bundle-coverage-policy", NEW_POLICY), r"(?i)policy.*not found|missing"),
            (DENSE, ("--bundle-ref", "HEAD^", "--bundle-coverage-policy", INVALID_POLICY), r"(?i)invalid.*policy.*json"),
            (self.repo / SPARSE, (), r"(?i)--repo.*--bundle-ref"),
        )
        for archive, options, diagnostic in settings:
            with self.subTest(archive=archive, options=options):
                result = self.verify(archive, options=("--repo", self.repo, *options))
                self.assert_error(result, diagnostic)

    def test_bundle_and_policy_paths_must_be_repository_relative_regular_blobs(self):
        settings = (
            (self.repo / DENSE, (), r"(?i)relative|traversal"),
            (f"../{DENSE}", (), r"(?i)relative|traversal"),
            (BUNDLE_LINK, (), r"(?i)regular file|symlink"),
            (DENSE, ("--bundle-coverage-policy", self.repo / SINGLE_POLICY), r"(?i)relative|traversal"),
            (DENSE, ("--bundle-coverage-policy", f"policies/../{SINGLE_POLICY}"), r"(?i)relative|traversal"),
            (DENSE, ("--bundle-coverage-policy", POLICY_LINK), r"(?i)regular file|symlink"),
        )
        for archive, options, diagnostic in settings:
            with self.subTest(archive=archive, options=options):
                result = self.verify(archive, options=("--repo", self.repo, "--bundle-ref", self.before, *options))
                self.assert_error(result, diagnostic)


if __name__ == "__main__":
    unittest.main()
