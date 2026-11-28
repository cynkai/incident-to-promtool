from contextlib import redirect_stdout
import hashlib
from html import unescape
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import incident_to_promtool


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "incident_to_promtool.py"
DEMO = ROOT / "demo"
PAYMENT = "payment_http_requests_total"
UNUSED_RULE = "rules/rules-2.yml"


def policy_bytes(*checks):
    return (json.dumps({"schema_version": 1, "checks": checks}, indent=2) + "\n").encode("utf-8")


class VerifyBundleBatchIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        workspace = tempfile.TemporaryDirectory()
        cls.addClassCleanup(workspace.cleanup)
        cls.workspace = Path(workspace.name)
        dense_source = DEMO / "incident.matrix.json"
        matrix = json.loads(dense_source.read_bytes())
        del matrix["data"]["result"][0]["values"][2]
        sparse_source = cls.workspace / "sparse response.json"
        sparse_source.write_text(json.dumps(matrix), encoding="utf-8")
        auxiliary_rule = cls.workspace / "independent recording rule.yml"
        auxiliary_rule.write_text(
            "groups:\n- name: recording\n  rules:\n  - record: unrelated_flag\n    expr: vector(1)\n", encoding="utf-8",
        )
        cls.complete = "complete [payment].zip"
        cls.sparse = "sparse & payment.zip"
        for name, source in ((cls.complete, dense_source), (cls.sparse, sparse_source)):
            result = cls.cli(
                "bundle", DEMO / "demo.json", "--matrix", source, "--output", name,
                "--rule-file", DEMO / "after.rules.yml", "--rule-file", auxiliary_rule,
            )
            if result.returncode:
                raise AssertionError(f"Could not create {name}:\n{result.stdout}{result.stderr}")

    @classmethod
    def cli(cls, *arguments):
        return subprocess.run(
            [sys.executable, CLI, *arguments], cwd=cls.workspace, capture_output=True, text=True, timeout=30,
        )

    def verify(self, paths, *options, output_format="json"):
        return self.cli("verify-bundle", *paths, "--format", output_format, *options)

    def assert_exit(self, result, expected):
        self.assertEqual(result.returncode, expected, f"{result.stdout}\n{result.stderr}")

    def assert_no_report(self, result, diagnostic):
        self.assert_exit(result, 2)
        self.assertEqual(result.stdout, "")
        self.assertRegex(result.stderr, diagnostic)

    def assert_batch(self, result, code, paths, statuses):
        self.assert_exit(result, code)
        report = json.loads(result.stdout)
        self.assertEqual(report["schema_version"], 1)
        self.assertIs(report["passed"], code == 0)
        self.assertEqual(report["summary"], {
            "total": len(paths), "passed": statuses.count("passed"),
            "coverage_failed": statuses.count("coverage_failed"), "errors": statuses.count("error"),
        })
        self.assertEqual([row["bundle_path"] for row in report["bundles"]], list(paths))
        self.assertEqual([row["status"] for row in report["bundles"]], list(statuses))
        return report

    def policy(self, filename, content):
        (self.workspace / filename).write_bytes(content)
        return filename

    def test_ordered_ungated_batch_and_existing_single_json_shape(self):
        paths = (self.sparse, self.complete)
        report = self.assert_batch(self.verify(paths), 0, paths, ("passed", "passed"))

        self.assertEqual(set(report), {"schema_version", "passed", "summary", "bundles"})
        for path, row in zip(paths, report["bundles"], strict=True):
            single = self.verify((path,))
            self.assert_exit(single, 0)
            with ZipFile(self.workspace / path) as archive:
                expected = sorted(name for name in archive.namelist() if name != "manifest.json")
            self.assertIn(UNUSED_RULE, expected)
            self.assertEqual(json.loads(single.stdout), {
                "schema_version": 1, "bundle_path": path, "verified_files": expected,
            })
            self.assertEqual(row, {"bundle_path": path, "status": "passed", "verified_files": expected})

    def test_batch_continues_after_integrity_errors_with_error_precedence(self):
        tampered = "changed archived rule.zip"
        with ZipFile(self.workspace / self.complete) as original, ZipFile(self.workspace / tampered, "w") as rewritten:
            for member in original.namelist():
                content = original.read(member)
                if member == UNUSED_RULE:
                    content += b"\n# tampered archival rule\n"
                rewritten.writestr(member, content)
        with ZipFile(self.workspace / tampered) as archive:
            self.assertIsNone(archive.testzip())
        corrupt = "undecodable archive.zip"
        (self.workspace / corrupt).write_bytes(b"not a ZIP archive")
        missing = "capture missing.zip"
        paths = (tampered, self.sparse, missing, self.complete, corrupt)
        options = ("--max-gap", "45s", "--require-metric", PAYMENT)
        outcome = self.verify(paths, *options)

        report = self.assert_batch(outcome, 2, paths, ("error", "coverage_failed", "error", "passed", "error"))
        changed_rule, sparse, absent, complete, unreadable = report["bundles"]
        for row, diagnostic in (
            (changed_rule, r"(?i)rules/rules-2\.yml.*(?:hash|sha-?256|digest)"),
            (absent, r"(?i)no such file|not found|missing"),
            (unreadable, r"(?i)zip|archive"),
        ):
            self.assertEqual(set(row), {"bundle_path", "status", "error"})
            self.assertRegex(row["error"], diagnostic)
        for row, maximum, passed in ((sparse, 60_000, False), (complete, 30_000, True)):
            self.assertIn(UNUSED_RULE, row["verified_files"])
            self.assertEqual(row["coverage"]["gate"], {"max_gap_ms": 45_000, "passed": passed})
            series, = row["coverage"]["series"]
            self.assertEqual(series["max_sample_gap"]["duration_ms"], maximum)
            self.assertEqual(row["coverage"]["required_metrics"], {"names": [PAYMENT], "missing": [], "passed": True})

        markdown = self.verify(paths, *options, output_format="markdown")
        self.assert_exit(markdown, 2)
        document = unescape(markdown.stdout)
        positions = [document.index(path) for path in paths]
        self.assertEqual(positions, sorted(positions))
        self.assertRegex(document, r"(?i)coverage|gap")

        single = self.verify((tampered,), *options)
        self.assert_no_report(single, r"(?i)sha-?256|hash|digest")

    def test_batch_isolates_an_lzma_decoder_failure(self):
        try:
            from lzma import LZMAError
        except ImportError:
            self.skipTest("LZMA decoder unavailable")

        first = str(self.workspace / self.sparse)
        second = str(self.workspace / self.complete)

        class ZipWithDecoderFailure(ZipFile):
            def open(self, *args, **kwargs):
                if self.filename == first:
                    raise LZMAError("synthetic decoder failure")
                return super().open(*args, **kwargs)

        output = StringIO()
        with patch.object(incident_to_promtool, "ZipFile", ZipWithDecoderFailure), redirect_stdout(output):
            status = incident_to_promtool.verify_bundle_main([first, second, "--format", "json"])

        self.assertEqual(status, 2)
        report = json.loads(output.getvalue())
        self.assertEqual(report["summary"], {"total": 2, "passed": 1, "coverage_failed": 0, "errors": 1})
        failed, passed = report["bundles"]
        self.assertEqual((failed["bundle_path"], failed["status"]), (first, "error"))
        self.assertIn("synthetic decoder failure", failed["error"])
        self.assertEqual((passed["bundle_path"], passed["status"]), (second, "passed"))
        self.assertIn(UNUSED_RULE, passed["verified_files"])

    def test_batch_policy_reorders_checks_to_inputs_and_reports_its_sha256(self):
        paths = (self.sparse, self.complete)
        for gap, code in (("45s", 1), ("60s", 0)):
            with self.subTest(gap=gap):
                content = policy_bytes(
                    {"source": self.complete, "required_metrics": [PAYMENT]},
                    {"source": self.sparse, "max_gap": gap},
                )
                path = self.policy(f"coverage & {gap}.json", content)
                statuses = ("coverage_failed" if code else "passed", "passed")
                result = self.verify(paths, "--bundle-coverage-policy", path)

                report = self.assert_batch(result, code, paths, statuses)
                self.assertEqual(report["policy"], {"path": path, "sha256": hashlib.sha256(content).hexdigest()})
                self.assertNotIn("bundle_commit", report)
                for row, options in zip(report["bundles"], (("--max-gap", gap), ("--require-metric", PAYMENT)), strict=True):
                    single = self.verify((row["bundle_path"],), *options)
                    expected_code = int(row["status"] != "passed")
                    self.assert_exit(single, expected_code)
                    self.assertEqual({key: value for key, value in row.items() if key != "status"}, {
                        key: value for key, value in json.loads(single.stdout).items() if key != "schema_version"
                    })

    def test_single_policy_check_may_omit_source_and_keeps_single_report_shape(self):
        content = policy_bytes({"required_metrics": ["service:missing_total"]})
        path = self.policy("single verify policy.json", content)
        result = self.verify((self.complete,), "--bundle-coverage-policy", path)

        self.assert_exit(result, 1)
        report = json.loads(result.stdout)
        self.assertEqual(set(report), {"schema_version", "bundle_path", "verified_files", "coverage", "policy"})
        self.assertEqual(report["bundle_path"], self.complete)
        self.assertEqual(report["policy"], {"path": path, "sha256": hashlib.sha256(content).hexdigest()})
        self.assertIsNone(report["coverage"]["gate"])
        self.assertEqual(report["coverage"]["required_metrics"], {
            "names": ["service:missing_total"], "missing": ["service:missing_total"], "passed": False,
        })

    def test_invalid_batch_policies_and_global_options_produce_no_report(self):
        paths = (self.complete, self.sparse)
        first = {"source": self.complete, "max_gap": "30s"}
        second = {"source": self.sparse, "required_metrics": [PAYMENT]}
        cases = (
            ("malformed", b"not JSON", r"(?i)json"),
            ("duplicate JSON key", b'{"schema_version":1,"checks":[{"max_gap":"1s","max_gap":"2s"}]}', r"(?i)duplicate"),
            ("missing bundle check", policy_bytes(first), r"(?i)missing|one check|sparse"),
            ("duplicate source", policy_bytes(first, first), r"(?i)duplicate|one check"),
            ("missing source", policy_bytes(first, {"max_gap": "45s"}), r"(?i)source"),
            ("alias is not exact", policy_bytes(first, {**second, "source": "./" + self.sparse}), r"(?i)source"),
        )
        for index, (name, content, diagnostic) in enumerate(cases):
            with self.subTest(case=name):
                policy = self.policy(f"bad verify policy {index}.json", content)
                self.assert_no_report(self.verify(paths, "--bundle-coverage-policy", policy), diagnostic)
        self.assert_no_report(
            self.verify(paths, "--bundle-coverage-policy", "absent policy.json"), r"(?i)no such file|not found|missing",
        )

        valid = self.policy("valid exclusive policy.json", policy_bytes(first, second))
        for flag, value in (("--max-gap", "1m"), ("--require-metric", PAYMENT)):
            with self.subTest(flag=flag):
                self.assert_no_report(
                    self.verify(paths, "--bundle-coverage-policy", valid, flag, value),
                    r"(?i)cannot.*combine|conflict|exclusive|choose",
                )
        self.assert_no_report(self.verify(paths, "--max-gap", "0ms"), r"(?i)positive|max.gap")
        self.assert_no_report(self.verify(paths, "--require-metric", "bad metric"), r"(?i)require.metric|metric name")

    def test_duplicate_cli_inputs_are_rejected_before_per_bundle_reporting(self):
        alias = "linked duplicate.zip"
        (self.workspace / alias).symlink_to(self.complete)
        for duplicate in (self.complete, "./" + self.complete, self.workspace / self.complete, alias):
            with self.subTest(duplicate=duplicate):
                result = self.verify((self.complete, duplicate, self.sparse))

                self.assert_no_report(result, r"(?i)duplicate|only once|more than once")
        missing = "same missing bundle.zip"
        self.assert_no_report(self.verify((missing, missing)), r"(?i)duplicate|only once|more than once")


if __name__ == "__main__":
    unittest.main()
