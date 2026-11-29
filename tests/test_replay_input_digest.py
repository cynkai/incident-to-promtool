import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "incident_to_promtool.py"
DEMO = ROOT / "demo"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))
FIXTURE = "payment incident.test.yml"
SUMMARY = "capture summary.json"
POLICY = "timing policy.json"
INPUT_DIGEST = "--fixture-inputs-sha256"


@unittest.skipUnless(PROMTOOL and shutil.which("git"), "Git and promtool are required for replay comparisons")
class ReplayInputDigestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.seed = Path(temporary.name)
        capture = subprocess.run([
            sys.executable, CLI, DEMO / "demo.json", "--matrix", DEMO / "incident.matrix.json",
            "--output", FIXTURE, "--summary-format", "json",
        ], cwd=cls.seed, capture_output=True, check=True, timeout=30)
        (cls.seed / SUMMARY).write_bytes(capture.stdout)
        shutil.copyfile(DEMO / "timing.policy.json", cls.seed / POLICY)
        shutil.copyfile(DEMO / "after.rules.yml", cls.seed / "rules.yml")
        for args in (("init", "--quiet"), ("add", "."), ("commit", "--quiet", "-m", "Capture incident")):
            subprocess.run([
                "git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgSign=false",
                "-c", f"core.hooksPath={os.devnull}", *args,
            ], cwd=cls.seed, capture_output=True, check=True, timeout=15)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.repo = self.directory / "clone"
        subprocess.run(["git", "clone", "--quiet", self.seed, self.repo], check=True, timeout=15)
        self.marker = self.directory / "promtool-ran"
        self.unexpected_promtool = self.directory / "unexpected-promtool"
        self.unexpected_promtool.write_text(
            f"#!/bin/sh\n: > {shlex.quote(str(self.marker))}\nexit 1\n", encoding="utf-8",
        )
        self.unexpected_promtool.chmod(0o700)

    def compare(self, paths, options, *, cwd=None, preflight=False, git_rules=False):
        output = Path(tempfile.mkdtemp(dir=self.directory))
        report, junit = output / "comparison.json", output / "comparison.xml"
        rules = (["--before-ref=HEAD", "--after-ref=HEAD", "--rule-file=rules.yml"] if git_rules else
                 ["--before", self.seed / "rules.yml", "--after", self.seed / "rules.yml"])
        result = subprocess.run([
            sys.executable, CLI, "compare", *rules, *options, "--json-report", report, "--junit-report", junit,
            "--promtool", self.unexpected_promtool if preflight else PROMTOOL, "--", *paths,
        ], cwd=cwd or self.repo, capture_output=True, text=True, timeout=30)
        if preflight:
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertEqual(result.stdout, "")
            diagnostic = result.stderr.strip().splitlines()[-1]
            self.assertRegex(diagnostic, r"(?i)fixture[- ]inputs")
            self.assertNotIn("unrecognized arguments", diagnostic)
            self.assertFalse(self.marker.exists(), "input validation must precede promtool")
            self.assertEqual(list(output.iterdir()), [])
            return diagnostic
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(report.read_bytes())

    def test_digest_is_opt_in_and_portable_between_checkouts(self):
        options = [f"--capture-summary={SUMMARY}", f"--timeline-policy={POLICY}"]
        default = self.compare([FIXTURE], options)
        self.assertNotIn("fixture_inputs_sha256", default)
        recorded = self.compare([FIXTURE], [*options, f"{INPUT_DIGEST}=record"], cwd=self.seed)
        digest = recorded["fixture_inputs_sha256"]
        self.assertRegex(digest, r"^[a-f0-9]{64}$")

        relocated = self.compare([self.repo / FIXTURE], [
            f"--capture-summary={self.repo / SUMMARY}", f"--timeline-policy={self.repo / POLICY}",
            f"{INPUT_DIGEST}={digest.upper()}",
        ])
        self.assertEqual(relocated["fixture_inputs_sha256"], digest)

    def test_each_byte_source_rejects_whitespace_drift_before_promtool(self):
        options = [f"--capture-summary={SUMMARY}", f"--timeline-policy={POLICY}"]
        digest = self.compare([FIXTURE], [*options, f"{INPUT_DIGEST}=record"])["fixture_inputs_sha256"]
        for name in (FIXTURE, SUMMARY, POLICY):
            with self.subTest(input=name):
                path = self.repo / name
                original = path.read_bytes()
                path.write_bytes(original + b"\n")
                try:
                    diagnostic = self.compare([FIXTURE], [*options, f"{INPUT_DIGEST}={digest}"], preflight=True)
                    hashes = set(re.findall(r"\b[a-f0-9]{64}\b", diagnostic))
                    self.assertIn(digest, hashes)
                    self.assertEqual(len(hashes), 2)
                finally:
                    path.write_bytes(original)

    def test_fixture_order_and_input_role_change_the_digest(self):
        fixture = (self.repo / FIXTURE).read_bytes()
        second = self.repo / "second.test.yml"
        second.write_bytes(fixture + b"\n")
        digest = self.compare([FIXTURE, second], [f"{INPUT_DIGEST}=record"])["fixture_inputs_sha256"]
        self.compare([second, FIXTURE], [f"{INPUT_DIGEST}={digest}"], preflight=True)

        # Both invocations present exactly the same bytes in the same order. Only the role of the second input changes.
        summary_or_fixture = {
            **json.loads(fixture), "schema_version": 1, "fixture_sha256": hashlib.sha256(fixture).hexdigest(),
        }
        second.write_text(json.dumps(summary_or_fixture), encoding="utf-8")
        recorded = self.compare([FIXTURE], [f"--capture-summary={second}", f"{INPUT_DIGEST}=record"])
        digest = recorded["fixture_inputs_sha256"]
        self.compare([FIXTURE, second], [f"{INPUT_DIGEST}={digest}"], preflight=True)

    def test_malformed_digest_and_fixture_ref_are_input_errors(self):
        for value in ("", "ab12", "z" * 64):
            with self.subTest(value=value):
                diagnostic = self.compare([FIXTURE], [f"{INPUT_DIGEST}={value}"], preflight=True)
                self.assertRegex(diagnostic, r"(?i)64|hex")
        diagnostic = self.compare([FIXTURE], ["--fixture-ref=HEAD", f"{INPUT_DIGEST}=record"],
                                  preflight=True, git_rules=True)
        self.assertIn("--fixture-ref", diagnostic)
