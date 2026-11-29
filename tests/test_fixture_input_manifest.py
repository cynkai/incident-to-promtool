from copy import deepcopy
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

from fixture_inputs import InputInventory, describe_drift, read_input_manifest


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "incident_to_promtool.py"
DEMO = ROOT / "demo"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))
FIXTURE, SUMMARY, POLICY = "payments.test.yml", "capture summary.json", "timing policy.json"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def manifest(*rows):
    tags = {"fixture": b"F", "capture_summary": b"S", "timeline_policy": b"P"}
    aggregate = hashlib.sha256()
    files = []
    for role, path, contents in rows:
        file_hash = hashlib.sha256(contents)
        aggregate.update(tags[role] + file_hash.digest())
        files.append({"role": role, "path": path, "sha256": file_hash.hexdigest()})
    return {"fixture_inputs": files, "fixture_inputs_sha256": aggregate.hexdigest()}


def read_document(document):
    return read_input_manifest(BytesIO(json.dumps(document).encode("utf-8")))


class InputInventoryTests(unittest.TestCase):
    def test_validates_manifest_roles_hashes_and_json_before_reading_inputs(self):
        fixture = ("fixture", FIXTURE, b"fixture")
        summary = ("capture_summary", SUMMARY, b"summary")
        policy = ("timeline_policy", POLICY, b"policy")
        good = manifest(fixture, summary, policy)
        expected = read_document({**good, "schema_version": 1, "commits": None})
        self.assertEqual(expected.files, good["fixture_inputs"])
        self.assertEqual(expected.sha256(), good["fixture_inputs_sha256"])

        invalid = [
            {}, [], {"fixture_inputs_sha256": good["fixture_inputs_sha256"]},
            {**good, "fixture_inputs": "not a list"}, {**good, "fixture_inputs_sha256": "0" * 64},
            manifest(), manifest(summary, fixture), manifest(fixture, fixture, summary),
            manifest(fixture, policy, fixture), manifest(fixture, policy, policy),
        ]
        for key, value in (("role", "rules"), ("path", 1), ("path", ""), ("path", "a\0b"),
                           ("sha256", "a" * 63), ("sha256", "x" * 64), ("sha256", "0" * 64)):
            changed = deepcopy(good)
            changed["fixture_inputs"][0][key] = value
            invalid.append(changed)
        for document in invalid:
            with self.subTest(document=document), self.assertRaises(ValueError):
                read_document(document)
        encoded = json.dumps(good).encode()
        for payload in (
            b"{", b"\xff", encoded + b"\n{}", b'{"nonstandard": NaN,' + encoded[1:],
            encoded.replace(b'"role": "fixture"', b'"role":"fixture","role":"fixture"'),
        ):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                read_input_manifest(BytesIO(payload))

    def test_drift_compares_role_slots_reports_reorder_add_and_omission(self):
        expected = read_document(manifest(
            ("fixture", "one.yml", b"one"), ("fixture", "two.yml", b"two"), ("timeline_policy", POLICY, b"policy"),
        ))
        actual = InputInventory()
        actual.add("fixture", "two.yml", digest(b"two"))
        actual.add("fixture", "one.yml", digest(b"one"))
        actual.add("fixture", "three.yml", digest(b"three"))
        message = describe_drift(expected, actual)
        for name in ("one.yml", "two.yml", "three.yml", POLICY):
            self.assertIn(name, message)
        self.assertIn("missing", message.lower())
        self.assertIn("extra", message.lower())

    def test_drift_caps_file_details_and_counts_omissions(self):
        names = [f"batch-{index:02}.test.yml" for index in range(14)]
        expected = read_document(manifest(*[("fixture", name, b"original") for name in names]))
        actual = InputInventory()
        for name in names:
            actual.add("fixture", name, digest(b"changed"))
        message = describe_drift(expected, actual)
        self.assertEqual(sum(name in message for name in names), 10)
        self.assertRegex(message, r"\b4\b")


@unittest.skipUnless(PROMTOOL, "promtool is required for comparing recorded incident inputs")
class FixtureInputManifestCliTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        capture = subprocess.run([
            sys.executable, CLI, DEMO / "demo.json", "--matrix", DEMO / "incident.matrix.json",
            "--output", FIXTURE, "--summary-format=json",
        ], cwd=self.directory, check=True, capture_output=True, timeout=30)
        (self.directory / SUMMARY).write_bytes(capture.stdout)
        shutil.copyfile(DEMO / "timing.policy.json", self.directory / POLICY)
        self.marker = self.directory / "promtool-ran"
        self.stub = self.directory / "unexpected-promtool"
        self.stub.write_text(f"#!/bin/sh\n: > {shlex.quote(str(self.marker))}\nexit 1\n", encoding="utf-8")
        self.stub.chmod(0o700)

    def compare(self, *options, fixture=FIXTURE, stdin=None, failure=False):
        output = Path(tempfile.mkdtemp(dir=self.directory))
        target = output / "review.json"
        rule = DEMO / "after.rules.yml"
        result = subprocess.run([
            sys.executable, CLI, "compare", "--before", rule, "--after", rule,
            f"--capture-summary={SUMMARY}", f"--timeline-policy={POLICY}", *options,
            "--json-report", target, "--junit-report", output / "review.xml",
            "--promtool", self.stub if failure else PROMTOOL, "--", fixture,
        ], cwd=self.directory, input=stdin, capture_output=True, timeout=30)
        if failure:
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertEqual(result.stdout, b"")
            self.assertFalse(self.marker.exists(), "manifest preflight must finish before promtool")
            self.assertEqual(list(output.iterdir()), [])
            return result.stderr.decode()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return target

    def test_full_report_and_stdin_verify_observed_bytes_across_renames(self):
        original = self.compare("--fixture-inputs-sha256=record")
        document = json.loads(original.read_bytes())
        expected = manifest(*[(role, name, (self.directory / name).read_bytes())
                              for role, name in (("fixture", FIXTURE), ("capture_summary", SUMMARY), ("timeline_policy", POLICY))])
        for key, value in expected.items():
            self.assertEqual(document[key], value)
        renamed = "renamed payment fixture.yml"
        (self.directory / FIXTURE).rename(self.directory / renamed)
        for source, stdin in ((str(original), None), ("-", original.read_bytes())):
            with self.subTest(source=source):
                verified = self.compare(f"--fixture-inputs-manifest={source}", fixture=renamed, stdin=stdin)
                report = json.loads(verified.read_bytes())
                self.assertEqual(report["fixture_inputs_sha256"], expected["fixture_inputs_sha256"])
                self.assertEqual(report["fixture_inputs"][0]["path"], renamed)

    def test_changed_fixture_missing_summary_and_changed_policy_in_one_error(self):
        original = self.compare("--fixture-inputs-sha256=record")
        for name in (FIXTURE, POLICY):
            path = self.directory / name
            path.write_bytes(path.read_bytes() + b"\n")
        (self.directory / SUMMARY).unlink()
        error = self.compare(f"--fixture-inputs-manifest={original}", failure=True)
        for name in (FIXTURE, SUMMARY, POLICY):
            self.assertIn(name, error)
        self.assertRegex(error.lower(), r"missing|unreadable|not found|no such file")
        for name in (FIXTURE, POLICY):
            self.assertIn(digest((self.directory / name).read_bytes()), error)

    def test_conflicting_aggregate_tampered_manifest_and_legacy_aggregate_only(self):
        original = self.compare("--fixture-inputs-sha256=record")
        report = json.loads(original.read_bytes())
        expected = report["fixture_inputs_sha256"]
        verified = self.compare(f"--fixture-inputs-sha256={expected}")
        self.assertEqual(json.loads(verified.read_bytes())["fixture_inputs_sha256"], expected)

        error = self.compare(f"--fixture-inputs-manifest={original}", "--fixture-inputs-sha256=" + "0" * 64,
                             failure=True)
        self.assertIn("manifest", error.lower())
        for content in (b"{broken", json.dumps({**report, "fixture_inputs_sha256": "1" * 64}).encode()):
            with self.subTest(content=content[:24]):
                error = self.compare("--fixture-inputs-manifest=-", stdin=content, failure=True)
                self.assertRegex(error.lower(), r"manifest|fixture_inputs")
        altered = manifest(
            ("fixture", FIXTURE, b"other fixture"), ("capture_summary", SUMMARY, (self.directory / SUMMARY).read_bytes()),
            ("timeline_policy", POLICY, (self.directory / POLICY).read_bytes()),
        )
        error = self.compare("--fixture-inputs-manifest=-", stdin=json.dumps(altered).encode(), failure=True)
        self.assertIn(FIXTURE, error)
        self.assertIn(altered["fixture_inputs_sha256"], error)
        self.assertIn(expected, error)
