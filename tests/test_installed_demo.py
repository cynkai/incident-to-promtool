import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from xml.etree import ElementTree


CLI = Path(__file__).resolve().parents[1] / "incident_to_promtool.py"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))
EXPORTED = {
    "demo.json", "incident.matrix.json", "before.rules.yml", "after.rules.yml",
    "payment.test.yml", "capture.json", "review.md", "review.json", "review.xml",
}


class InstalledDemoTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.cwd = self.work / "outside any checkout"
        self.cwd.mkdir()
        self.bin = self.work / "tools without git"
        self.bin.mkdir()
        if PROMTOOL:
            (self.bin / "promtool").symlink_to(Path(PROMTOOL).resolve())

    def cli(self, *arguments, cwd=None):
        env = {key: value for key, value in os.environ.items() if key != "PROMTOOL"}
        env["PATH"] = str(self.bin)
        return subprocess.run([sys.executable, CLI, *arguments], cwd=cwd or self.cwd, env=env,
                              text=True, capture_output=True, timeout=30)

    @unittest.skipUnless(PROMTOOL, "promtool unavailable; set PROMTOOL to its path")
    def test_default_demo_writes_only_the_comparison_to_stdout(self):
        result = self.cli("demo")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith("## Prometheus alert comparison"), result.stdout)
        self.assertIn("## Prometheus alert firing timeline", result.stdout)
        self.assertIn("PaymentErrorsHigh", result.stdout)
        self.assertIn("| Before | Failed | 1/2 |", result.stdout)
        self.assertIn("| After | Passed | 2/2 |", result.stdout)
        self.assertEqual(list(self.cwd.iterdir()), [])

    @unittest.skipUnless(PROMTOOL, "promtool unavailable; set PROMTOOL to its path")
    def test_exported_incidents_reproduce_gate_and_native_reports_after_relocation(self):
        for duration, status, first_firing in (
            ("2m", 0, 330_000), ("6m", 1, 570_000), ("3m30s", 0, 420_000),
            ("3m31s", 1, 450_000), ("0s", 0, 210_000),
        ):
            with self.subTest(candidate=duration):
                original = self.cwd / f"export {duration}"
                result = self.cli("demo", "--candidate-for", duration, "--promtool", PROMTOOL,
                                  "--output-dir", original.name)
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertEqual({path.name for path in original.iterdir()}, EXPORTED)
                self.assertEqual(result.stdout, (original / "review.md").read_text(encoding="utf-8"))

                copied = self.work / f"moved incident {duration}"
                shutil.copytree(original, copied)
                shutil.rmtree(original)
                capture = json.loads((copied / "capture.json").read_bytes())
                report = json.loads((copied / "review.json").read_bytes())
                fixture, = report["fixtures"]
                timeline = report["timeline"]
                checksum = hashlib.sha256((copied / "payment.test.yml").read_bytes()).hexdigest()
                self.assertEqual((capture["fixture_sha256"], fixture["sha256"], timeline["fixture_sha256"]),
                                 (checksum, checksum, checksum))
                self.assertEqual(fixture["path"], "payment.test.yml")
                self.assertEqual(fixture["capture_summary"], "capture.json")
                self.assertEqual(report["summary"]["before"], {"matched": 1, "total": 2})
                self.assertEqual(report["summary"]["after"], {"matched": 2 - status, "total": 2})
                self.assertEqual(report["gate"], {"mode": "strict", "passed": status == 0})
                self.assertEqual(timeline["deadline_gate"]["fire_by_ms"], 420_000)
                self.assertEqual(timeline["deadline_gate"]["passed"], status == 0)
                group, = timeline["groups"]
                self.assertEqual(group["before"]["first_firing_offset_ms"], 570_000)
                self.assertEqual(group["after"]["first_firing_offset_ms"], first_firing)
                junit = ElementTree.parse(copied / "review.xml").getroot()
                self.assertEqual((junit.get("tests"), junit.get("failures")), ("3", str(2 * status)))

                regenerated = self.cli("demo.json", "--matrix", "incident.matrix.json", "--output", "regenerated.test.yml",
                                       "--summary-format", "json", cwd=copied)
                self.assertEqual(regenerated.returncode, 0, regenerated.stderr)
                self.assertEqual(json.loads(regenerated.stdout)["fixture_sha256"], checksum)
                self.assertEqual((copied / "regenerated.test.yml").read_bytes(), (copied / "payment.test.yml").read_bytes())
                replay = self.cli(
                    "compare", "payment.test.yml", "--before", "before.rules.yml", "--after", "after.rules.yml",
                    "--capture-summary", "capture.json", "--timeline-alertname", "PaymentErrorsHigh",
                    "--timeline-end", "10m", "--timeline-fire-by", "7m",
                    "--json-report", "replayed.json", "--junit-report", "replayed.xml", cwd=copied,
                )
                self.assertEqual(replay.returncode, status, replay.stderr)
                self.assertEqual(replay.stdout, result.stdout)
                for extension in ("json", "xml"):
                    self.assertEqual((copied / f"replayed.{extension}").read_bytes(),
                                     (copied / f"review.{extension}").read_bytes())

    def test_invalid_duration_missing_tool_and_engine_errors_leave_no_partial_output(self):
        broken = self.bin / "broken-promtool"
        broken.write_text("#!/bin/sh\necho 'simulated native replay failure' >&2\nexit 7\n", encoding="utf-8")
        broken.chmod(0o755)
        for name, arguments, diagnostic in (
            ("duration", ["--candidate-for", "not-a-duration", "--promtool", broken], r"(duration|candidate-for)"),
            ("missing", ["--promtool", self.bin / "absent-promtool"], r"promtool"),
            ("engine", ["--promtool", broken], r"simulated native replay failure"),
        ):
            with self.subTest(error=name):
                result = self.cli("demo", "--output-dir", "exported example", *arguments)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertRegex(result.stderr.lower(), diagnostic)
                self.assertEqual(list(self.cwd.iterdir()), [])

    @unittest.skipUnless(PROMTOOL, "promtool unavailable; set PROMTOOL to its path")
    def test_export_refuses_an_existing_directory_without_overwriting_the_report(self):
        target = self.cwd / "my review"
        target.mkdir()
        sentinel = target / "review.json"
        sentinel.write_bytes(b"keep this report\n")
        result = self.cli("demo", "--output-dir", target)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertRegex(result.stderr.lower(), r"(exist|overwrite)")
        self.assertEqual(list(target.iterdir()), [sentinel])
        self.assertEqual(sentinel.read_bytes(), b"keep this report\n")


if __name__ == "__main__":
    unittest.main()
