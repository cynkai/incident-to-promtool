from contextlib import contextmanager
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
from unittest.mock import patch
import warnings
from zipfile import ZIP_STORED, ZipFile

import fixture_archive
from fixture_inputs import InputInventory, read_input_manifest
from incident_to_promtool import pack_working_inputs


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "incident_to_promtool.py"
DEMO = ROOT / "demo"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))
FIXTURE, SUMMARY, POLICY = "incidents/결제 1.test.yml", "capture summary.json", "timing.json"


class FixtureInputArchiveTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.base = self.directory / "original checkout"
        self.base.mkdir()
        self.archive = self.directory / "fixture inputs.zip"
        self.inventory = InputInventory()
        self.sources = [
            ("fixture", FIXTURE, bytes(range(256)) * 4097),
            ("capture_summary", SUMMARY, b"capture\r\nwith a trailing newline\n"),
            ("timeline_policy", POLICY, b"\xef\xbb\xbfpolicy bytes"),
        ]
        for role, name, content in self.sources:
            source = self.base / name
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_bytes(content)
            self.inventory.add(role, name, hashlib.sha256(content).hexdigest())
        self.layout = [(role, Path(name)) for role, name, _ in self.sources]
        self.report = self.directory / "review.json"
        self.report.write_text(json.dumps({
            "fixture_inputs": self.inventory.files, "fixture_inputs_sha256": self.inventory.sha256(),
        }), encoding="utf-8")

    def pack(self):
        return subprocess.run([
            sys.executable, CLI, "pack-inputs", self.report, "--base-dir", self.base, "--output", self.archive,
        ], cwd=self.directory, capture_output=True, timeout=10)

    def test_archive_preserves_arbitrary_bytes_and_discards_source_paths_as_member_names(self):
        result = self.pack()
        self.assertEqual(result.returncode, 0, result.stderr)
        shutil.rmtree(self.base)
        with ZipFile(self.archive) as archive:
            self.assertEqual(set(archive.namelist()), {"manifest.json", "000001", "000002", "000003"})
            with archive.open("manifest.json") as source:
                self.assertEqual(read_input_manifest(source).files, self.inventory.files)
        with fixture_archive.open_input_archive(self.archive, self.layout) as read:
            for role, name, content in self.sources:
                self.assertEqual(read(role, Path(name)), content)

    def test_existing_output_survives_and_partially_packed_sources_are_never_published(self):
        original = b"previous contents\n"
        self.archive.write_bytes(original)
        self.assertNotEqual(self.pack().returncode, 0)
        self.assertEqual(self.archive.read_bytes(), original)
        self.archive.unlink()

        source = self.base / SUMMARY
        source.write_bytes(b"changed since recording")
        result = self.pack()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(SUMMARY, result.stderr.decode())
        self.assertFalse(self.archive.exists())
        source.unlink()
        self.assertNotEqual(self.pack().returncode, 0)
        if hasattr(os, "mkfifo"):
            os.mkfifo(source)
            self.assertNotEqual(self.pack().returncode, 0)
        self.assertEqual(set(self.directory.iterdir()), {self.base, self.report})

    def test_change_to_a_later_input_while_packing_rejects_the_archive(self):
        open_source = fixture_archive.open_regular_input
        modified = []

        @contextmanager
        def change_after_first_input(path):
            with open_source(path) as source:
                yield source
            if Path(path) == self.base / FIXTURE and not modified:
                (self.base / SUMMARY).write_bytes(b"edited during pack")
                modified.append(path)

        with patch.object(fixture_archive, "open_regular_input", change_after_first_input):
            with self.assertRaises((ValueError, OSError)):
                pack_working_inputs(self.inventory, self.archive, self.base)
        self.assertTrue(modified)
        self.assertEqual(set(self.directory.iterdir()), {self.base, self.report})

    def test_bytes_changed_after_the_source_read_are_not_published_under_the_old_hash(self):
        open_source = fixture_archive.open_regular_input
        first = self.base / FIXTURE
        modified = []

        @contextmanager
        def edit_after_original_read(path):
            with open_source(path) as source:
                yield source
            if Path(path) == first and not modified:
                first.write_bytes(b"new checkout bytes")
                modified.append(path)

        with patch.object(fixture_archive, "open_regular_input", edit_after_original_read):
            try:
                pack_working_inputs(self.inventory, self.archive, self.base)
            except (OSError, ValueError):
                self.assertFalse(self.archive.exists())
            else:
                with ZipFile(self.archive) as archive:
                    self.assertEqual(archive.read("000001"), self.sources[0][2])
        self.assertTrue(modified)

    def test_damaged_payload_and_missing_extra_duplicate_or_modified_members_are_rejected(self):
        pack_working_inputs(self.inventory, self.archive, self.base)
        with ZipFile(self.archive) as original:
            members = [(info.filename, original.read(info)) for info in original.infolist()]
        alternate = self.directory / "modified.zip"
        corruptions = {
            "missing payload": [(name, data) for name, data in members if name != "000002"],
            "missing manifest": [(name, data) for name, data in members if name != "manifest.json"],
            "unexpected member": [*members, ("extra.json", b"extra")],
            "duplicate member": [*members, ("000001", self.sources[0][2])],
            "incorrect member digest": [(name, b"changed" if name == "000002" else data) for name, data in members],
            "bad member CRC": members,
        }
        for kind, entries in corruptions.items():
            with self.subTest(kind=kind):
                with warnings.catch_warnings(), ZipFile(alternate, "w", compression=ZIP_STORED) as archive:
                    warnings.filterwarnings("ignore", message="Duplicate name", category=UserWarning)
                    for name, data in entries:
                        archive.writestr(name, data)
                if kind == "bad member CRC":
                    original = self.sources[1][2]
                    data = alternate.read_bytes()
                    self.assertEqual(data.count(original), 1)
                    alternate.write_bytes(data.replace(original, b"X" + original[1:]))
                with self.assertRaises((ValueError, OSError)):
                    with fixture_archive.open_input_archive(alternate, self.layout) as read:
                        for role, path in self.layout:
                            read(role, path)

    @unittest.skipUnless(PROMTOOL, "promtool is required for a complete comparison")
    def test_compare_uses_archived_labels_and_pinned_sha_after_original_tree_is_removed(self):
        (self.base / FIXTURE).unlink()
        capture = subprocess.run([
            sys.executable, CLI, DEMO / "demo.json", "--matrix", DEMO / "incident.matrix.json",
            "--output", FIXTURE, "--summary-format=json",
        ], cwd=self.base, capture_output=True, check=True, timeout=30)
        (self.base / SUMMARY).write_bytes(capture.stdout)
        shutil.copyfile(DEMO / "timing.policy.json", self.base / POLICY)
        rules = DEMO / "after.rules.yml"
        command = [sys.executable, CLI, "compare", "--before", rules, "--after", rules,
                   f"--capture-summary={SUMMARY}", f"--timeline-policy={POLICY}"]
        self.report.unlink()
        subprocess.run([*command, "--fixture-inputs-sha256=record", "--json-report", self.report,
                        "--promtool", PROMTOOL, "--", FIXTURE], cwd=self.base, capture_output=True, check=True, timeout=30)
        original = json.loads(self.report.read_bytes())
        pin = original["fixture_inputs_sha256"]
        packed = self.pack()
        self.assertEqual(packed.returncode, 0, packed.stderr)
        shutil.rmtree(self.base)

        archived = self.directory / "archived.json"
        command += [f"--fixture-inputs-archive={self.archive}"]
        subprocess.run([*command, f"--fixture-inputs-sha256={pin}", "--json-report", archived,
                        "--promtool", PROMTOOL, "--", FIXTURE], cwd=self.directory,
                       capture_output=True, check=True, timeout=30)
        report = json.loads(archived.read_bytes())
        for key in ("fixtures", "fixture_inputs", "fixture_inputs_sha256", "timeline_policy", "gate"):
            self.assertEqual(report[key], original[key])
        self.assertFalse((self.directory / "incidents").exists(), "replay must not extract fixture paths")

        marker = self.directory / "promtool-ran"
        stub = self.directory / "unexpected-promtool"
        stub.write_text(f"#!/bin/sh\n: > {shlex.quote(str(marker))}\nexit 1\n", encoding="utf-8")
        stub.chmod(0o700)
        for fixture, digest in ((FIXTURE, "0" * 64), ("wrong-label.yml", pin)):
            with self.subTest(fixture=fixture, digest=digest):
                output = self.directory / "failed.json"
                result = subprocess.run([*command, f"--fixture-inputs-sha256={digest}", "--json-report", output,
                                         "--promtool", stub, "--", fixture], cwd=self.directory,
                                        capture_output=True, timeout=30)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertFalse(marker.exists())
                self.assertFalse(output.exists())
