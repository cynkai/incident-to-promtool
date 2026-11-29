import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


CLI = Path(__file__).resolve().parents[1] / "incident_to_promtool.py"
ROLE_TAGS = {"fixture": b"F", "capture_summary": b"S", "timeline_policy": b"P"}


class VerifyInputsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.checkout = self.root / "checkout"
        self.checkout.mkdir()
        self.reports = self.root / "download"
        self.reports.mkdir()
        self.empty_path = self.root / "no-tools"
        self.empty_path.mkdir()
        self.absolute = self.root / "별도 정책.json"
        self.second_fixture = b"\xff" * (1024 * 1024) + b"\x00end"
        entries = [
            ("fixture", "unchanged.yml", b"first test"),
            ("capture_summary", "first summary.json", b"first summary"),
            ("fixture", "second.yml", self.second_fixture),
            ("capture_summary", "second summary.json", b"second summary"),
            ("timeline_policy", str(self.absolute), b"policy"),
        ]
        # Reproduce the aggregate format used by the original compare command.
        aggregate = hashlib.sha256()
        files = []
        for role, path, data in entries:
            (self.checkout / path).write_bytes(data)
            digest = hashlib.sha256(data).digest()
            aggregate.update(ROLE_TAGS[role] + digest)
            files.append({"role": role, "path": path, "sha256": digest.hex()})
        self.report = {"schema_version": 1, "fixture_inputs": files, "fixture_inputs_sha256": aggregate.hexdigest()}
        self.report_path = self.reports / "review.json"
        self.report_path.write_text(json.dumps(self.report), encoding="utf-8")

    def verify(self, *args, cwd=None, stdin=None):
        before = set(self.root.rglob("*"))
        result = subprocess.run(
            [sys.executable, "-B", CLI, "verify-inputs", *args], cwd=cwd or self.checkout,
            env={**os.environ, "PATH": str(self.empty_path)}, input=stdin,
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(set(self.root.rglob("*")), before, "verification must not create report files")
        return result

    def test_match_from_report_file_or_stdin_uses_requested_base_and_preserves_absolute_paths(self):
        for result in (
            self.verify(self.report_path),
            self.verify("-", "--base-dir", "../checkout", cwd=self.reports, stdin=json.dumps(self.report)),
        ):
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stderr, "")
            self.assertIn(self.report["fixture_inputs_sha256"], result.stdout)
            self.assertRegex(result.stdout, r"\b5 working inputs\b")

    def test_mixed_changes_report_every_differing_role_and_slot(self):
        (self.checkout / "first summary.json").unlink()
        changed = self.second_fixture[:-1] + b"!"
        (self.checkout / "second.yml").write_bytes(changed)
        directory = self.checkout / "second summary.json"
        directory.unlink()
        directory.mkdir()
        self.absolute.write_bytes(b"changed policy")

        result = self.verify(self.report_path)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("unchanged.yml", result.stderr)
        expected = [
            ("missing capture summary #1", "unavailable"), ("changed fixture #2", hashlib.sha256(changed).hexdigest()),
            ("unreadable capture summary #2", "unavailable"), ("changed timeline policy #1", hashlib.sha256(b"changed policy").hexdigest()),
        ]
        for (label, actual), row in zip(expected, self.report["fixture_inputs"][1:], strict=True):
            with self.subTest(label=label):
                matching = [line for line in result.stderr.splitlines() if label in line]
                self.assertEqual(len(matching), 1, result.stderr)
                detail = matching[0]
                self.assertIn(repr(row["path"]), detail)
                self.assertIn(f"expected {row['sha256']}", detail)
                self.assertIn(f"actual {actual}", detail)
                if label == "missing capture summary #1":
                    self.assertRegex(detail.lower(), "no such|missing|not found")
                if label == "unreadable capture summary #2":
                    self.assertRegex(detail.lower(), "directory|regular file|denied")

    def test_older_report_without_individual_hashes_explains_missing_metadata(self):
        for report in ({"schema_version": 1}, {"fixture_inputs_sha256": self.report["fixture_inputs_sha256"]}):
            with self.subTest(report=report):
                result = self.verify("-", stdin=json.dumps(report))
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertIn("fixture_inputs", result.stderr)
                self.assertRegex(result.stderr.lower(), "per.file|individual")

    def test_invalid_base_directory_is_an_input_error(self):
        for base in (self.root / "missing", self.report_path):
            with self.subTest(base=base):
                result = self.verify(self.report_path, "--base-dir", base)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertIn("directory", result.stderr)
                self.assertIn(repr(str(base)), result.stderr)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "named pipes require POSIX")
    def test_rejects_a_named_pipe_without_waiting_for_a_writer(self):
        path = self.checkout / "unchanged.yml"
        path.unlink()
        os.mkfifo(path)
        result = self.verify(self.report_path)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("fixture #1", result.stderr)
        self.assertIn(path.name, result.stderr)
        self.assertIn("unavailable", result.stderr)
