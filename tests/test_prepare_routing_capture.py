import importlib.util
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
AMTOOL = shutil.which(os.environ.get("AMTOOL", "amtool"))
HAS_ENGINE = AMTOOL and importlib.util.find_spec("yaml")


class PrepareRoutingCaptureTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.source = self.root / "production webhook.json"
        self.output = self.root / "routing fixture.json"
        self.page = {"tenant": "private-customer-id", "severity": "page", "service": "결제"}
        self.warning = {"severity": "warning", "service": "결제"}
        self.labels = [self.warning, self.page, self.page, {}]
        self.payload = {
            "version": "4", "truncatedAlerts": 0, "receiver": "retired",
            "externalURL": "https://example.invalid/internal", "groupLabels": {"private": "metadata"},
            "commonAnnotations": {"summary": "private incident"},
            "alerts": [{"labels": labels, "annotations": {"description": "private incident"},
                        "startsAt": "2025-01-01T00:00:00Z", "fingerprint": "private id",
                        "generatorURL": "https://example.invalid/query"}
                       for labels in self.labels],
        }
        self.source.write_text(json.dumps(self.payload), encoding="utf-8")

    def cli(self, *args, status=0, stdin=None, no_site=False):
        command = [sys.executable, *(["-S"] if no_site else []), CLI, *args]
        result = subprocess.run(command, cwd=self.root, input=stdin, capture_output=True,
                                text=True, encoding="utf-8", timeout=40)
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        if status and args[0] == "prepare-routing-capture":
            self.assertEqual(result.stdout, "")
            self.assertTrue(result.stderr.strip())
        return result

    def prepare(self, *options, **kwargs):
        return self.cli("prepare-routing-capture", self.source, *options, **kwargs)

    def config(self, filename, routes):
        receivers = sorted({"fallback", *(route["receiver"] for route in routes)})
        config = {"route": {"receiver": "fallback", "routes": routes},
                  "receivers": [{"name": name} for name in receivers]}
        path = self.root / filename
        path.write_text(json.dumps(config), encoding="utf-8")
        return path

    def test_default_keeps_every_label_and_discards_all_other_fields_without_optional_packages(self):
        original = self.source.read_text(encoding="utf-8")
        expected = {"version": "4", "alerts": [{"labels": row} for row in self.labels]}
        result = self.prepare(no_site=True)
        self.assertEqual(json.loads(result.stdout), expected)
        self.assertTrue(result.stdout.endswith("\n"))
        reordered = {"alerts": [{"labels": dict(reversed(list(row.items())))} for row in self.labels]}
        written = self.cli("prepare-routing-capture", "-", "--output", self.output, stdin=json.dumps(reordered),
                           no_site=True)
        self.assertEqual(written.stdout, "")
        self.assertEqual(self.output.read_bytes(), result.stdout.encode())
        self.assertEqual(self.source.read_text(encoding="utf-8"), original)
        self.assertEqual(self.cli("prepare-routing-capture", self.output).stdout, result.stdout)

    def test_keep_label_projects_each_row_and_preserves_empty_rows_and_duplicates(self):
        result = self.prepare("--keep-label", "tenant", "--keep-label", "tenant", no_site=True)
        expected = [{}, {"tenant": self.page["tenant"]}, {"tenant": self.page["tenant"]}, {}]
        self.assertEqual(json.loads(result.stdout)["alerts"], [{"labels": row} for row in expected])
        for missing in ("Tenant", "ten*", ""):
            with self.subTest(missing=missing):
                self.prepare("--keep-label", "tenant", "--keep-label", missing, "--output", self.output, status=2)
                self.assertFalse(self.output.exists())

    def test_malformed_inputs_never_create_or_emit_a_partial_capture(self):
        bad_inputs = [
            "{", '{"alerts":[{"labels":{},"labels":{"later":"value"}}]}',
            json.dumps({**self.payload, "truncatedAlerts": 1}),
            json.dumps({"alerts": [{"labels": {"service": "ok"}}, {"labels": {"discarded": False}}]}),
        ]
        for raw in bad_inputs:
            with self.subTest(raw=raw):
                self.cli("prepare-routing-capture", "-", "--keep-label", "service", "--output", self.output,
                         stdin=raw, status=2)
                self.assertFalse(self.output.exists())

    def test_existing_output_and_input_paths_are_never_overwritten(self):
        original = self.source.read_bytes()
        self.output.write_bytes(b"keep this file")
        for destination in (self.output, self.source):
            with self.subTest(destination=destination):
                self.prepare("--output", destination, status=2)
                self.assertEqual(self.output.read_bytes(), b"keep this file")
                self.assertEqual(self.source.read_bytes(), original)

    def test_verify_match_counts_requires_at_least_one_verification_config(self):
        result = self.prepare("--verify-match-counts", "--output", self.output, status=2, no_site=True)
        self.assertIn("--verify-match-counts requires --verify-config", result.stderr)
        self.assertFalse(self.output.exists())

    @unittest.skipUnless(HAS_ENGINE, "needs amtool and PyYAML")
    def test_count_verification_blocks_both_lost_and_extra_matches_for_the_same_receiver(self):
        paging = {"receiver": "pager", "matchers": ['severity="page"']}
        single = self.config("single.yml", [paging])
        for matcher, before, after in [('tenant!=""', 2, 1), ('tenant=""', 1, 2)]:
            with self.subTest(matcher=matcher):
                extra = {"receiver": "pager", "matchers": ['severity="page"', matcher], "continue": True}
                double = self.config("overlap.yml", [extra, paging])
                options = ("--keep-label", "severity", "--verify-config", single, "--verify-config", double,
                           "--amtool", AMTOOL)
                projected = self.prepare(*options)
                self.assertEqual(json.loads(projected.stdout)["alerts"][1]["labels"], {"severity": "page"})

                result = self.prepare(*options, "--verify-match-counts", "--output", self.output, status=1)
                self.assertIn("overlap.yml, alert 2", result.stderr)
                self.assertIn(f'receiver match counts changed from {{"pager": {before}}} to {{"pager": {after}}}',
                              result.stderr)
                self.assertNotIn("private-customer-id", result.stderr)
                self.assertFalse(self.output.exists())

                kept = self.prepare(*options, "--keep-label", "tenant", "--verify-match-counts")
                self.assertEqual(json.loads(kept.stdout)["alerts"][1]["labels"],
                                 {"severity": "page", "tenant": self.page["tenant"]})

    @unittest.skipUnless(HAS_ENGINE, "needs amtool and PyYAML")
    def test_verified_projection_replays_the_same_receiver_diffs_and_junit_verdicts(self):
        before = self.config("old config.yml", [{"receiver": "pager", "matchers": ['severity="page"']}])
        after = self.config("new config.yml", [{"receiver": "triage", "matchers": ['service="결제"']}])
        self.prepare("--keep-label", "service", "--keep-label", "severity", "--amtool", AMTOOL,
                     "--verify-config", before, "--verify-config", after, "--output", self.output)
        self.assertNotIn("private-customer-id", self.output.read_text(encoding="utf-8"))

        def replay(path, junit):
            result = self.cli("compare-routing", path, "--before", before, "--after", after, "--amtool", AMTOOL,
                              "--format", "json", "--junit-report", junit, status=1)
            report = json.loads(result.stdout)
            cases = ElementTree.parse(junit).findall(".//testcase")
            rows = [{key: value for key, value in row.items() if key != "labels"}
                    for row in report["webhooks"][0]["alerts"]]
            return report["summary"], rows, [case.find("failure") is not None for case in cases]

        original = replay(self.source, self.root / "original.xml")
        self.assertEqual(original[2], [True, True, True, False])
        self.assertEqual(replay(self.output, self.root / "prepared.xml"), original)

    @unittest.skipUnless(HAS_ENGINE, "needs amtool and PyYAML")
    def test_second_config_can_lose_one_of_two_receivers_and_withholds_the_fixture(self):
        paging = {"receiver": "pager", "matchers": ['severity="page"']}
        safe = self.config("first.yml", [paging])
        additional = {"receiver": "audit", "continue": True, "matchers": ['tenant!=""']}
        affected = self.config("second.yml", [additional, paging])
        result = self.prepare("--keep-label", "severity", "--amtool", AMTOOL, "--verify-config", safe,
                              "--verify-config", affected, "--output", self.output, status=1)
        for detail in ("second.yml", "alert 2", "audit", "pager"):
            self.assertIn(detail, result.stderr)
        self.assertNotIn("private-customer-id", result.stderr)
        self.assertFalse(self.output.exists())

    @unittest.skipUnless(importlib.util.find_spec("yaml"), "needs PyYAML")
    def test_requested_verification_requires_a_working_engine_even_if_labels_are_unchanged(self):
        config = self.config("valid.yml", [])
        self.prepare("--verify-config", config, "--amtool", self.root / "missing tool",
                     "--output", self.output, status=2)
        self.assertFalse(self.output.exists())

    @unittest.skipUnless(os.name == "posix" and importlib.util.find_spec("yaml"), "needs a script executable and PyYAML")
    def test_engine_diagnostics_do_not_disclose_capture_labels(self):
        config = self.config("valid.yml", [])
        tool = self.root / "diagnostic amtool"
        tool.write_text(f"#!{sys.executable}\nimport sys\nprint(repr(sys.argv), file=sys.stderr)\nsys.exit(7)\n",
                        encoding="utf-8")
        tool.chmod(0o700)
        result = self.prepare("--verify-config", config, "--amtool", tool, "--output", self.output, status=2)
        self.assertIn("amtool", result.stderr)
        self.assertIn("valid.yml", result.stderr)
        self.assertNotIn("warning", result.stderr)
        self.assertNotIn("결제", result.stderr)
        self.assertFalse(self.output.exists())

    @unittest.skipUnless(HAS_ENGINE, "needs amtool and PyYAML")
    def test_invalid_later_config_never_publishes_a_fixture_after_a_passing_check(self):
        valid = self.config("valid.yml", [])
        invalid = self.root / "broken.yml"
        invalid.write_text("route: [\n", encoding="utf-8")
        result = self.prepare("--keep-label", "severity", "--verify-config", valid, "--verify-config", invalid,
                              "--amtool", AMTOOL, "--output", self.output, status=2)
        self.assertIn("broken.yml", result.stderr)
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
