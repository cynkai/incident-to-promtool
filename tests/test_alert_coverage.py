import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "incident_to_promtool.py"
REGION = ROOT / "demo/region"
RULE = REGION / "after.rules.yml"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))
YAML = importlib.util.find_spec("yaml")


def check(name, count, total, positives, fixtures, status="covered"):
    return {"alertname": name, "rule_count": count, "checkpoints": total,
            "positive_checkpoints": positives, "fixtures": fixtures, "status": status}


@unittest.skipUnless(PROMTOOL, "requires promtool")
class AlertCoverageTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def run_cli(self, *args, status=0, isolated=False):
        flags = ["-E", "-S"] if isolated else []
        result = subprocess.run([sys.executable, *flags, CLI, *args], cwd=self.root, text=True,
                                capture_output=True, timeout=30)
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        return result

    def quiet(self, *names):
        tests = [{"interval": "1m", "input_series": [{"series": "queue", "values": "0 1"}],
                  "alert_rule_test": [{"alertname": name, "eval_time": "1m", "exp_alerts": []}]} for name in names]
        fixture = {"rule_files": ["rules.yml"], "evaluation_interval": "1m", "tests": tests}
        (self.root / "quiet.yml").write_text(json.dumps(fixture), encoding="utf-8")

    def compare(self, mode, checks, *args):
        failures = [row["status"] for row in checks if row["status"] != "covered"]
        result = self.run_cli(*args, "--promtool", PROMTOOL, "--alert-coverage", mode,
                              "--json-report", mode + ".json", "--junit-report", mode + ".xml",
                              status=int(bool(failures)))
        report = json.loads((self.root / (mode + ".json")).read_bytes())
        self.assertTrue(report["gate"]["passed"])
        self.assertEqual(report["alert_coverage"], {"mode": mode, "passed": not failures, "checks": checks})
        self.assertIn("Alert rule coverage", result.stdout)
        for status, description in (("missing_rule", "Missing alert rule"), ("untested", "No checkpoints"),
                                    ("no_positive", "No positive checkpoint")):
            if status in failures:
                self.assertIn(description, result.stdout)
        root = ElementTree.parse(self.root / (mode + ".xml")).getroot()
        suite, = root.findall("testsuite[@name='Alert rule coverage']")
        self.assertEqual(suite.get("tests"), str(len(checks)))
        self.assertEqual(suite.get("failures"), str(len(failures)))
        self.assertEqual(root.get("tests"), str(len(root.findall(".//testcase"))))
        self.assertEqual(root.get("failures"), str(len(failures)))
        self.assertCountEqual([f.get("type") for f in suite.findall(".//failure")], failures)
        for row, case in zip(checks, suite.findall("testcase"), strict=True):
            self.assertEqual(case.get("name"), row["alertname"])
            if row["status"] != "covered":
                self.assertEqual(json.loads(case.findtext("failure")), row)
        return report

    def test_disabled_mode_needs_no_yaml_and_missing_extra_does_not_write_reports(self):
        self.quiet("Removed")
        args = ("compare", "quiet.yml", "--before", RULE, "--after", RULE, "--promtool", PROMTOOL)
        self.run_cli(*args, "--json-report", "legacy.json", isolated=True)
        self.assertNotIn("alert_coverage", json.loads((self.root / "legacy.json").read_bytes()))
        error = self.run_cli(*args, "--alert-coverage", "referenced", "--json-report", "out.json",
                             "--junit-report", "out.xml", isolated=True, status=2)
        self.assertIn("PyYAML", error.stderr)
        self.assertFalse((self.root / "out.json").exists())
        self.assertFalse((self.root / "out.xml").exists())

    @unittest.skipUnless(YAML, "requires PyYAML")
    def test_null_group_and_rule_entries_do_not_hide_an_alert(self):
        (self.root / "sparse.yml").write_text(
            "groups: [null, {name: g, rules: [null, {alert: First, expr: 'vector(1)'}, null]}, null]\n",
            encoding="utf-8",
        )
        checkpoint = {"alertname": "First", "eval_time": "1m", "exp_alerts": [{}]}
        fixture = {"rule_files": ["sparse.yml"], "evaluation_interval": "1m",
                   "tests": [{"interval": "1m", "input_series": [], "alert_rule_test": [checkpoint]}]}
        (self.root / "first.test.yml").write_text(json.dumps(fixture), encoding="utf-8")
        self.compare("positive", [check("First", 1, 1, 1, ["first.test.yml"])],
                     "compare", "first.test.yml", "--before", "sparse.yml", "--after", "sparse.yml")

    @unittest.skipUnless(YAML, "requires PyYAML")
    def test_malformed_expected_instance_cannot_count_as_positive(self):
        self.quiet("QueueBacklog")
        path = self.root / "quiet.yml"
        data = json.loads(path.read_bytes())
        data["tests"][0]["alert_rule_test"][0]["exp_alerts"] = [None]
        path.write_text(json.dumps(data), encoding="utf-8")
        result = self.run_cli("compare", "quiet.yml", "--before", RULE, "--after", RULE,
                              "--alert-coverage", "positive", "--json-report", "out.json",
                              "--promtool", "missing-engine", status=2)
        self.assertIn("exp_alerts", result.stderr)
        self.assertFalse((self.root / "out.json").exists())

    @unittest.skipUnless(YAML, "requires PyYAML")
    def test_union_preserves_fixture_order_and_counts_checkpoints_not_instances(self):
        self.run_cli("bundle", REGION / "demo.json", "--matrix", REGION / "incident.matrix.json",
                     "--rule-file", RULE, "--output", "region.zip")
        with ZipFile(self.root / "region.zip") as archive:
            (self.root / "west and east.yml").write_bytes(archive.read("incident.test.yml"))
        self.quiet("QueueBacklog", "on", "QueueBacklog")
        # The second definition never fires. The alert named 'on' must keep its scalar spelling.
        (self.root / "other.yml").write_text(
            "groups:\n- name: billing\n  rules:\n  - alert: on\n    expr: queue < 0\n"
            "  - alert: QueueBacklog\n    expr: queue > 999\n  - record: queue_total\n    expr: sum(queue)\n"
            "---\ngroups:\n- name: ignored\n  rules:\n  - alert: Later\n    expr: vector(1)\n", encoding="utf-8",
        )
        args = ("compare", "west and east.yml", "quiet.yml", "--before", RULE, "--after", RULE,
                "--after", "other.yml")
        queue = check("QueueBacklog", 2, 4, 1, ["west and east.yml", "quiet.yml"])
        other = check("on", 1, 1, 0, ["quiet.yml"])
        self.compare("all", [queue, other], *args)
        self.compare("positive", [queue, {**other, "status": "no_positive"}], *args)

    @unittest.skipUnless(YAML, "requires PyYAML")
    def test_recording_rule_cannot_satisfy_a_missing_alert_even_for_regressions(self):
        self.quiet("QueueBacklog")
        (self.root / "record.yml").write_text(
            "groups:\n- name: checkout\n  rules:\n  - record: QueueBacklog\n    expr: queue\n", encoding="utf-8",
        )
        report = self.compare("referenced", [check("QueueBacklog", 0, 1, 0, ["quiet.yml"], "missing_rule")],
                              "compare", "quiet.yml", "--before", RULE, "--after", "record.yml",
                              "--gate", "regressions", "--timeline-alertname", "QueueBacklog",
                              "--timeline-end", "1m", "--timeline-quiet-through", "1m")
        self.assertTrue(report["timeline"]["quiet_gate"]["passed"])
        self.assertEqual(report["summary"]["newly_failed"], 0)

    @unittest.skipUnless(YAML, "requires PyYAML")
    def test_native_coverage_on_converted_kubernetes_rules_ignores_unrelated_objects(self):
        self.quiet("QueueBacklog")
        rules = [{"alert": name, "expr": "queue > 5"} for name in ("QueueBacklog", "Untested")]
        resource = {"apiVersion": "monitoring.coreos.com/v1", "kind": "PrometheusRule",
                    "metadata": {"name": "checkout"}, "spec": {"groups": [{"name": "queue", "rules": rules}]}}
        unrelated = {"apiVersion": "v1", "kind": "ConfigMap", "data": {"alert": "Decoy"}}
        wrapper = {"apiVersion": "v1", "kind": "List", "items": [unrelated, resource]}
        (self.root / "render.yml").write_text(json.dumps(wrapper), encoding="utf-8")
        args = ("compare", "quiet.yml", "--rule-format", "kubernetes", "--before", "render.yml",
                "--after", "render.yml")
        queue = check("QueueBacklog", 1, 1, 0, ["quiet.yml"])
        self.compare("referenced", [queue], *args)
        self.compare("all", [queue, check("Untested", 1, 0, 0, [], "untested")], *args)

    @unittest.skipUnless(YAML and shutil.which("git"), "requires PyYAML and git")
    def test_bundle_coverage_reads_committed_candidate_and_historical_fixture(self):
        def git(*args):
            subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                            "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={os.devnull}", *args],
                           cwd=self.root, capture_output=True, check=True, timeout=15)

        git("init", "--quiet")
        self.run_cli("bundle", REGION / "demo.json", "--matrix", REGION / "incident.matrix.json",
                     "--rule-file", RULE, "--output", "capture.zip")
        queue = check("QueueBacklog", 1, 2, 1, ["capture.zip!incident.test.yml"])
        self.compare("positive", [queue], "compare-bundle", "capture.zip", "--after", RULE)
        git("add", "capture.zip")
        git("commit", "-qm", "Save the incident")
        proposed = self.root / "candidate.yml"
        proposed.write_text(RULE.read_text(encoding="utf-8") + "      - alert: Untested\n        expr: queue > 999\n",
                            encoding="utf-8")
        git("add", "candidate.yml")
        git("commit", "-qm", "Add an alert")
        (self.root / "capture.zip").unlink()
        proposed.write_bytes(RULE.read_bytes())
        args = ("compare-bundle", "capture.zip", "--bundle-ref", "HEAD^", "--after-ref", "HEAD",
                "--rule-file", "candidate.yml")
        self.compare("referenced", [queue], *args)
        self.compare("all", [queue, check("Untested", 1, 0, 0, [], "untested")], *args)
