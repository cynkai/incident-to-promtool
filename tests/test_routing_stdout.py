from contextlib import redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from alertmanager_routing import check_routing_main, compare_routing_main


CLI = Path(__file__).resolve().parents[1] / "incident_to_promtool.py"


@unittest.skipUnless(os.name == "posix" and importlib.util.find_spec("yaml"), "needs POSIX pipes and PyYAML")
class RoutingStdoutTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.capture = self.root / "capture.json"
        self.config = self.root / "routes.yml"
        self.config.write_text("route: {receiver: desk}\nreceivers: [{name: desk}]\n", encoding="utf-8")
        self.amtool = self.root / "amtool"
        self.amtool.write_text(f"#!{sys.executable}\nprint('desk')\n", encoding="utf-8")
        self.amtool.chmod(0o700)

    def commands(self):
        # The comparison passes and the exact-receiver check fails. Both need exit 2 on I/O errors.
        check = ["check-routing", self.capture, "--config", self.config, "--expect-receiver", "pager"]
        compare = ["compare-routing", self.capture, "--before", self.config, "--after", self.config]
        for command, formats in ((check, ("json", "markdown")), (compare, ("json", "markdown", "junit"))):
            for fmt in formats:
                yield [*command, "--format", fmt, "--amtool", self.amtool]

    def write_alert(self, name):
        self.capture.write_text(json.dumps({"alerts": [{"labels": {"alertname": name}}]}), encoding="utf-8")

    def assert_output_error(self, command, destination, reason):
        result = subprocess.run([sys.executable, CLI, *command], stdout=destination, stderr=subprocess.PIPE,
                                timeout=20, env={**os.environ, "LC_ALL": "C"})
        self.assertEqual(result.returncode, 2, result.stderr)
        lines = result.stderr.splitlines()
        self.assertEqual(len(lines), 1, result.stderr)
        self.assertTrue(lines[0].startswith(b"error:"), result.stderr)
        self.assertIn(reason, lines[0])

    @unittest.skipUnless(Path("/dev/full").exists(), "needs /dev/full")
    def test_full_destination_is_an_output_error_for_buffered_and_large_reports(self):
        for name in ("Small", "Large" * 4096):
            self.write_alert(name)
            for command in self.commands():
                with self.subTest(size=len(name), command=command[0], fmt=command[-3]), open("/dev/full", "wb") as full:
                    self.assert_output_error(command, full, b"No space left")

    def test_closed_pipeline_is_an_output_error(self):
        self.write_alert("QueueFull")
        read_fd, write_fd = os.pipe()
        os.close(read_fd)
        with os.fdopen(write_fd, "wb") as pipe:
            for command in self.commands():
                with self.subTest(command=command[0], fmt=command[-3]):
                    self.assert_output_error(command, pipe, b"Broken pipe")

    def test_text_reports_support_redirected_in_memory_stdout(self):
        self.write_alert("QueueFull")
        for command in self.commands():
            fmt = command[-3]
            if fmt == "junit":
                continue
            main = check_routing_main if command[0] == "check-routing" else compare_routing_main
            with self.subTest(command=command[0], fmt=fmt), redirect_stdout(io.StringIO()) as output:
                status = main([str(arg) for arg in command[1:]])
                self.assertEqual(status, 1 if main is check_routing_main else 0)
                if fmt == "json":
                    self.assertEqual(json.loads(output.getvalue())["passed"], status == 0)
                else:
                    self.assertIn("QueueFull", output.getvalue())


if __name__ == "__main__":
    unittest.main()
