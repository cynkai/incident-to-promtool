import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from xml.etree import ElementTree


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "incident_to_promtool.py"
DEMO = ROOT / "demo"


class VerifyBundleReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.bundle = Path(directory.name) / "payment & <API>.zip"
        subprocess.run([
            sys.executable, CLI, "bundle", DEMO / "demo.json", "--matrix", DEMO / "incident.matrix.json",
            "--output", cls.bundle,
        ], capture_output=True, text=True, check=True, timeout=30)

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)
        self.machine = self.work / "report.json"
        self.xml = self.work / "report.xml"

    def verify(self, *args, status):
        result = subprocess.run([sys.executable, CLI, "verify-bundle", *args], cwd=self.work,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        return result

    def assert_counts(self, node, tests, failures, errors):
        expected = {"tests": str(tests), "failures": str(failures), "errors": str(errors), "skipped": "0"}
        self.assertEqual({key: node.get(key) for key in expected}, expected)

    def test_sidecars_are_independent_and_preserve_single_stdout(self):
        original = self.verify(self.bundle, "--format", "json", status=0)
        with_json = self.verify(self.bundle, "--format", "json", "--json-report", self.machine, status=0)
        self.assertEqual(with_json.stdout, original.stdout)
        self.assertEqual(json.loads(self.machine.read_bytes()), json.loads(original.stdout))
        self.assertNotIn("bundles", json.loads(original.stdout))
        self.assertFalse(self.xml.exists())

        original = self.verify(self.bundle, "--max-gap", "29s", status=1)
        with_xml = self.verify(self.bundle, "--max-gap", "29s", "--junit-report", self.xml, status=1)
        self.assertEqual(with_xml.stdout, original.stdout)
        root = ElementTree.parse(self.xml).getroot()
        self.assert_counts(root, 2, 1, 0)
        integrity, coverage = root.findall("testsuite")
        self.assert_counts(integrity, 1, 0, 0)
        self.assert_counts(coverage, 1, 1, 0)
        self.assertEqual(coverage.find("testcase/failure").get("type"), "max-gap")

    def test_batch_option_produces_one_result_for_a_valid_or_missing_bundle(self):
        for index, (path, expected, status) in enumerate(((self.bundle, "passed", 0), ("missing.zip", "error", 2))):
            with self.subTest(path=path):
                xml = self.work / f"{index}.xml"
                result = self.verify("--batch", path, "--format", "json", "--junit-report", xml, status=status)
                report = json.loads(result.stdout)
                self.assertIs(report["passed"], status == 0)
                row, = report["bundles"]
                self.assertEqual((row["bundle_path"], row["status"]), (str(path), expected))
                root = ElementTree.parse(xml).getroot()
                self.assert_counts(root, 1, 0, int(status == 2))
                case, = root.findall(".//testcase")
                self.assertEqual(case.get("classname"), str(path))
                self.assertEqual(case.find("error") is not None, status == 2)

    def test_mixed_batch_records_every_archive_and_only_evaluated_coverage_checks(self):
        other = "same samples.zip"
        missing = "missing & <payment>.zip"
        shutil.copyfile(self.bundle, self.work / other)
        policy = self.work / "policy.json"
        policy.write_text(json.dumps({"schema_version": 1, "checks": [
            {"source": other, "max_gap": "30s"},
            {"source": missing, "max_gap": "45s"},
            {"source": str(self.bundle), "max_gap": "29s", "required_metrics": ["absent_metric"]},
        ]}), encoding="utf-8")
        paths = [missing, str(self.bundle), other]
        result = self.verify(*paths, "--bundle-coverage-policy", policy, "--json-report", self.machine,
                             "--junit-report", self.xml, status=2)

        self.assertIn("## Incident bundle verification", result.stdout)
        self.assertEqual(json.loads(self.machine.read_bytes())["summary"],
                         {"total": 3, "passed": 1, "coverage_failed": 1, "errors": 1})
        root = ElementTree.parse(self.xml).getroot()
        self.assert_counts(root, 6, 2, 1)
        integrity, coverage = root.findall("testsuite")
        self.assertEqual([integrity.get("name"), coverage.get("name")], ["Bundle integrity", "Bundle sample coverage"])
        self.assert_counts(integrity, 3, 0, 1)
        cases = integrity.findall("testcase")
        self.assertEqual([case.get("classname") for case in cases], paths)
        self.assertIn(missing, cases[0].findtext("error"))
        self.assertEqual(len(integrity.findall(".//error")), 1)
        self.assertFalse(integrity.findall(".//failure"))
        self.assert_counts(coverage, 3, 2, 0)
        self.assertEqual([case.get("classname") for case in coverage.findall("testcase")], [paths[1], paths[1], other])
        details = {item.get("type"): item.text for item in coverage.findall("testcase/failure")}
        self.assertIn("29s", details["max-gap"])
        self.assertIn("absent_metric", details["required-metrics"])

    def test_global_and_legacy_single_errors_publish_nothing(self):
        for args in ((self.bundle, "--batch", "--max-gap", "0s"), ("missing.zip",)):
            with self.subTest(args=args):
                result = self.verify(*args, "--json-report", self.machine, "--junit-report", self.xml, status=2)
                self.assertTrue(result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertEqual(list(self.work.iterdir()), [])

    def test_report_cannot_create_a_missing_local_bundle_through_a_directory_alias(self):
        directory = self.work / "archives"
        directory.mkdir()
        alias = self.work / "linked archives"
        alias.symlink_to(directory, target_is_directory=True)
        missing = directory / "missing.zip"
        target = alias / missing.name
        for machine, xml in ((target, self.xml), (self.machine, target)):
            with self.subTest(machine=machine, xml=xml):
                result = self.verify(missing, self.bundle, "--json-report", machine, "--junit-report", xml, status=2)
                self.assertTrue(result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertEqual(list(directory.iterdir()), [])
                self.assertFalse(self.machine.exists())
                self.assertFalse(self.xml.exists())

    def test_report_output_conflicts_preserve_existing_files_and_leave_no_partial_output(self):
        for existing in (self.machine, self.xml):
            with self.subTest(existing=existing):
                existing.write_bytes(b"existing report")
                result = self.verify(self.bundle, "--json-report", self.machine, "--junit-report", self.xml, status=2)
                self.assertEqual(result.stdout, "")
                self.assertIn(existing.name, result.stderr)
                self.assertEqual(list(self.work.iterdir()), [existing])
                self.assertEqual(existing.read_bytes(), b"existing report")
                existing.unlink()
        for destination in (self.machine, self.work / "missing directory" / "report.xml"):
            with self.subTest(destination=destination):
                result = self.verify(self.bundle, "--json-report", self.machine, "--junit-report", destination, status=2)
                self.assertEqual(result.stdout, "")
                self.assertTrue(result.stderr)
                self.assertEqual(list(self.work.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
