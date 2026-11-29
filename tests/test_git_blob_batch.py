from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import incident_to_promtool


@unittest.skipUnless(shutil.which("git"), "Git is required for batch object reads")
class GitBlobBatchTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.repo = Path(workspace.name)
        self.git("init", "--quiet")

    def git(self, *args, data=None):
        return subprocess.check_output(["git", "-C", self.repo, *args], input=data, timeout=15)

    def store(self, content):
        return self.git("hash-object", "-w", "--stdin", data=content).decode("ascii").strip()

    def copy(self, copy_blob, oid):
        with tempfile.TemporaryFile() as output:
            copy_blob(oid, output)
            output.seek(0)
            return output.read()

    def test_consecutive_binary_multichunk_and_empty_blobs_are_byte_exact(self):
        large = bytes(range(256)) * 9000
        contents = (large, b"", b"frame\n\x00\r\n", large)
        objects = [self.store(content) for content in contents]
        with incident_to_promtool.git_blob_batch(self.repo) as copy_blob:
            for oid, expected in zip(objects, contents):
                self.assertEqual(self.copy(copy_blob, oid), expected)

    def test_missing_blob_preserves_git_diagnostic_and_next_blob_can_be_read(self):
        missing = self.git("hash-object", "--stdin", data=b"unwritten object").decode("ascii").strip()
        single = subprocess.run(
            ["git", "--no-replace-objects", "-C", self.repo, "cat-file", "blob", missing],
            capture_output=True, text=True, timeout=15,
        )
        self.assertNotEqual(single.returncode, 0)
        oid = self.store(b"next blob")
        with (
            patch.object(incident_to_promtool, "git_output", wraps=incident_to_promtool.git_output) as single_read,
            incident_to_promtool.git_blob_batch(self.repo) as copy_blob,
        ):
            with self.assertRaises(ValueError) as error:
                self.copy(copy_blob, missing)
            self.assertEqual(str(error.exception), single.stderr.strip())
            self.assertEqual(self.copy(copy_blob, oid), b"next blob")
        self.assertEqual([call.args[1:] for call in single_read.call_args_list], [("cat-file", "blob", missing)])

    def test_stopped_reader_retries_into_empty_destination_and_is_reaped(self):
        content = b"actual object bytes"
        oid = self.store(content)
        # The test subprocess stops partway through one streamed response, after
        # enough bytes have arrived to fill a whole copy chunk at the receiver.
        interrupted_reader = """
import sys
oid = sys.stdin.buffer.readline().strip()
sys.stdout.buffer.write(oid + b" blob 2097152\\n" + b"x" * (1024 * 1024 + 17))
"""
        popen = subprocess.Popen
        readers = []

        def start(command, *args, **kwargs):
            if "--batch" in command:
                process = popen([sys.executable, "-c", interrupted_reader], *args, **kwargs)
                readers.append(process)
                return process
            return popen(command, *args, **kwargs)

        with patch.object(subprocess, "Popen", side_effect=start):
            with incident_to_promtool.git_blob_batch(self.repo) as copy_blob:
                self.assertEqual(self.copy(copy_blob, oid), content)
                self.assertEqual(self.copy(copy_blob, oid), content)
        self.assertTrue(readers)
        self.assertTrue(all(process.returncode is not None for process in readers))

    def test_read_respects_original_object_even_with_git_replace_ref(self):
        original = self.store(b"archived bytes")
        other = self.store(b"replacement bytes")
        self.git("replace", original, other)
        self.assertEqual(self.git("cat-file", "blob", original), b"replacement bytes")
        with incident_to_promtool.git_blob_batch(self.repo) as copy_blob:
            self.assertEqual(self.copy(copy_blob, original), b"archived bytes")
