import hashlib
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from candidate_export import export_candidate_main


CLI = Path(__file__).resolve().parents[1] / "incident_to_promtool.py"
DOCUMENTS = (b"# first\r\ngroups: []\r\n", b"# second\ngroups: []\n")


class CandidateExportTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.archive = self.root / "passing rules.zip"
        self.destination = self.root / "exported rules"

    def write_archive(self, names, *, gate="strict", corrupt_second=False, sweep=None):
        hashes = [hashlib.sha256(doc).hexdigest() for doc in DOCUMENTS]
        manifest = {
            "schema_version": 1, "kind": "incident-to-promtool/passing-rules", "gate": gate,
            "candidates": [{"name": name, "rules": hashes} for name in names],
        }
        if sweep:
            manifest["sweep"] = sweep
        with ZipFile(self.archive, "w") as archive:
            archive.writestr("manifest.json", json.dumps(manifest))
            for index, (digest, doc) in enumerate(zip(hashes, DOCUMENTS)):
                archive.writestr(f"rules/{digest}.yml", b"changed" if index == 1 and corrupt_second else doc)

    def run_cli(self, *args, status=0):
        result = subprocess.run(
            [sys.executable, "-S", CLI, "export-candidate", self.archive, *args], cwd=self.root,
            env={**os.environ, "PATH": "", "PYTHONPATH": ""}, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(result.returncode, status, result.stderr)
        if status:
            self.assertEqual(result.stdout, "")
        return result

    def test_exact_selection_and_readable_names_without_external_tools(self):
        names = ["Z 팀's rollout", "--east/phase 1"]
        self.write_archive(names, gate="regressions")
        listing = self.run_cli("--list").stdout
        self.assertIn("regressions", listing)
        self.assertIn("Previously failing checkpoints", listing)
        self.assertLess(listing.index(repr(names[0])), listing.index(repr(names[1])))
        for args in ((), ("--candidate=",), ("--candidate", "z 팀's rollout")):
            with self.subTest(args=args):
                self.assertIn("--list", self.run_cli("--output-dir", self.destination, *args, status=2).stderr)
                self.assertFalse(self.destination.exists())
        self.run_cli("--list", "--candidate=", status=2)
        exported = self.run_cli("--output-dir", self.destination, f"--candidate={names[1]}").stdout
        self.assertIn("Checkpoint gate regressions. Previously failing checkpoints", exported)
        self.assertEqual([p.read_bytes() for p in sorted(self.destination.iterdir())], list(DOCUMENTS))

    def test_listing_names_the_sweep_and_rejects_a_corrupt_second_document_on_export(self):
        self.write_archive(["60s"], sweep={"alertname": "Queue", "fields": ["keep_firing_for"]})
        listing = self.run_cli("--list").stdout
        for text in ("Queue", "keep_firing_for", "60s"):
            self.assertIn(text, listing)
        self.write_archive(["60s"], corrupt_second=True)
        self.run_cli("--output-dir", self.destination, status=2)
        self.assertEqual(list(self.root.iterdir()), [self.archive])

    def test_existing_output_and_dangling_symlink_are_preserved(self):
        self.write_archive(["only"])
        self.destination.mkdir()
        previous = self.destination / "rules-1.yml"
        previous.write_bytes(b"original\n")
        self.run_cli("--output-dir", self.destination, status=2)
        self.assertEqual(previous.read_bytes(), b"original\n")
        dangling = self.root / "missing target"
        link = self.root / "linked destination"
        link.symlink_to(dangling, target_is_directory=True)
        self.run_cli("--output-dir", link, status=2)
        self.assertTrue(link.is_symlink())
        self.assertFalse(dangling.exists())

    def test_disk_write_failure_rolls_back_already_copied_files(self):
        self.write_archive(["only"])

        def copy(source, output):
            output.write(source.read(3))
            if Path(output.name).name == "rules-2.yml":
                raise OSError("output write failed")
            output.write(source.read())

        stdout, stderr = StringIO(), StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr), self.assertRaises(SystemExit) as failure:
            with patch("incident_to_promtool_demo.export_example.shutil.copyfileobj", side_effect=copy):
                export_candidate_main([str(self.archive), "--output-dir", str(self.destination)])
        self.assertEqual(failure.exception.code, 2)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("output write failed", stderr.getvalue())
        self.assertEqual(list(self.root.iterdir()), [self.archive])
