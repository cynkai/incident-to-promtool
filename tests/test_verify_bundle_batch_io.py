import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "incident_to_promtool.py"
PATHS = ["incidents/-large [결제].zip", "incidents/0\nnext.zip",
         *(f"incidents/payment-{i}.zip" for i in range(12))]


def git(repo, *args, check=True):
    return subprocess.run([
        "git", "-C", repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={os.devnull}", *args,
    ], capture_output=True, check=check, timeout=30)


@unittest.skipUnless(shutil.which("git"), "Committed batch verification requires Git")
class VerifyBundleBatchIOTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.work = Path(temp.name)
        cls.repo = cls.work / "test repo"
        (cls.repo / "incidents").mkdir(parents=True)
        small = cls.work / "source.zip"
        subprocess.run([
            sys.executable, CLI, "bundle", ROOT / "demo/demo.json", "--matrix", ROOT / "demo/incident.matrix.json",
            "--output", small,
        ], capture_output=True, check=True, timeout=30)
        # Store a large, correctly hashed rule uncompressed so the Git blob spans multiple read chunks.
        with ZipFile(small) as archive, ZipFile(cls.repo / PATHS[0], "w") as large:
            manifest = json.loads(archive.read("manifest.json"))
            for name in manifest["files"]:
                data = archive.read(name)
                if name.startswith("rules/"):
                    data += b"\n# " + b"x" * (1024 * 1024)
                    manifest["files"][name] = hashlib.sha256(data).hexdigest()
                large.writestr(name, data)
            large.writestr("manifest.json", json.dumps(manifest))
        for path in PATHS[1:]:
            shutil.copyfile(small, cls.repo / path)
            with ZipFile(cls.repo / path, "a") as archive:
                archive.comment = path.encode("utf-8")
        (cls.repo / "link.zip").symlink_to(PATHS[0])
        (cls.repo / "broken.zip").write_bytes(b"damaged archive")
        cls.mixed = ["missing.zip", PATHS[0], "incidents", "link.zip", "broken.zip", "./alias.zip", PATHS[1]]
        policy = {"schema_version": 1, "checks": [
            {"source": path, "max_gap": "29s" if path == PATHS[0] else "30s"} for path in reversed(cls.mixed)
        ]}
        (cls.repo / "policy.json").write_text(json.dumps(policy), encoding="utf-8")
        git(cls.repo, "init", "-q")
        git(cls.repo, "add", "-A")
        git(cls.repo, "commit", "-qm", "Commit test bundles")

    def verify(self, *args, status=0, cwd=None):
        with tempfile.TemporaryDirectory() as directory:
            trace = Path(directory) / "git-events.jsonl"
            result = subprocess.run(
                [sys.executable, CLI, "verify-bundle", "--bundle-ref", "HEAD", "--format", "json", *args],
                cwd=cwd or self.repo / "incidents", env={**os.environ, "GIT_TRACE2_EVENT": str(trace)},
                text=True, capture_output=True, timeout=30,
            )
            self.assertEqual(result.returncode, status, result.stderr + result.stdout)
            events = [json.loads(line) for line in trace.read_bytes().splitlines()]
            commands = [event["argv"] for event in events if event["event"] == "start"]
        return json.loads(result.stdout), commands

    def test_directory_and_explicit_verification_share_one_blob_process(self):
        for options, paths in ((["--bundle-dir", "incidents"], sorted(PATHS)), (["--", *reversed(PATHS)], PATHS[::-1])):
            with self.subTest(selector=options[0]):
                report, commands = self.verify("--max-gap", "30s", *options)
                self.assertEqual(report["summary"]["passed"], len(PATHS))
                self.assertEqual([row["bundle_path"] for row in report["bundles"]], paths)
                self.assertTrue(all(row["coverage"]["gate"]["passed"] for row in report["bundles"]))
                reads = [args for args in commands if "cat-file" in args]
                self.assertEqual(len(reads), 1, reads)
                self.assertIn("--batch", reads[0])
                lookups = [args for args in commands if "ls-tree" in args]
                self.assertEqual(len(lookups), 1, lookups)

    def test_mixed_inputs_retain_diagnostics_and_path_specific_policy(self):
        report, _ = self.verify("--bundle-coverage-policy", "policy.json", "--", *self.mixed, status=2)
        rows = report["bundles"]
        self.assertEqual([row["bundle_path"] for row in rows], self.mixed)
        self.assertEqual([row["status"] for row in rows],
                         ["error", "coverage_failed", "error", "error", "error", "error", "passed"])
        for index, expected in ((0, "not found"), (2, "not a regular file"), (3, "not a regular file"),
                                (4, "incident bundle ZIP"), (5, "relative to the repository root")):
            self.assertIn(expected, rows[index]["error"])
        self.assertEqual(rows[1]["coverage"]["gate"]["max_gap_ms"], 29_000)
        self.assertEqual(rows[-1]["coverage"]["gate"]["max_gap_ms"], 30_000)

    def test_unchanged_selection_does_not_open_blob_reader(self):
        report, commands = self.verify("--bundle-dir", "incidents", "--changed-since", "HEAD")
        self.assertEqual(report["summary"]["total"], 0)
        self.assertFalse(any("cat-file" in args for args in commands), commands)

    def test_long_explicit_path_list_crosses_metadata_batches(self):
        missing = [f"incidents/{i:03}-{'x' * 200}.zip" for i in range(100)]
        paths = [PATHS[0], *missing, PATHS[1]]
        report, commands = self.verify("--", *paths, status=2)
        self.assertEqual([row["bundle_path"] for row in report["bundles"]], paths)
        self.assertEqual(report["summary"], {"total": 102, "passed": 2, "coverage_failed": 0, "errors": 100})
        self.assertEqual([row["bundle_path"] for row in report["bundles"] if row["status"] == "passed"], PATHS[:2])
        lookups = sum("ls-tree" in args for args in commands)
        self.assertGreater(lookups, 1)
        self.assertLess(lookups, len(paths) // 2)
        self.assertEqual(sum("cat-file" in args for args in commands), 1)

    def test_sha256_repository_streams_full_object_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            result = git(repo, "init", "-q", "--object-format=sha256", check=False)
            if result.returncode:
                self.skipTest("Git does not support SHA-256 repositories")
            for index, source in enumerate(PATHS[:2]):
                shutil.copyfile(self.repo / source, repo / f"{index}.zip")
            git(repo, "add", "-A")
            git(repo, "commit", "-qm", "Commit SHA-256 bundles")
            report, commands = self.verify("--bundle-dir", ".", cwd=repo)
            self.assertEqual(len(report["bundle_commit"]), 64)
            self.assertEqual(report["summary"]["passed"], 2)
            reads = [args for args in commands if "cat-file" in args]
            self.assertEqual(len(reads), 1, reads)
            self.assertIn("--batch", reads[0])
