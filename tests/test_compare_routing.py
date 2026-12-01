from collections import Counter
from hashlib import sha256
from html import unescape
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
HAS_YAML = importlib.util.find_spec("yaml") is not None


class CompareRoutingTests(unittest.TestCase):
    before = "./before config.yml"
    after = "after config.yml"
    first = "first webhook.json"
    second = "./결제.json"

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.config(self.before, {})
        self.config(self.after, {})
        self.webhook(self.first, [{}])

    def config(self, path, teams, fallback="fallback"):
        routes = [{"receiver": receiver, "continue": True, "matchers": [f'team="{team}"']}
                  for team, receivers in teams.items() for receiver in receivers]
        route = {"receiver": fallback}
        if routes:
            route["routes"] = routes
        names = sorted({fallback} | {entry["receiver"] for entry in routes})
        data = {"route": route, "receivers": [{"name": name} for name in names]}
        (self.root / path).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    def webhook(self, path, labels):
        data = {"alerts": [{"labels": row} for row in labels]}
        (self.root / path).write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")

    def source(self, path):
        return {"path": path, "sha256": sha256((self.root / path).read_bytes()).hexdigest()}

    def run_cli(self, *webhooks, gate=None, fmt="json", amtool=AMTOOL, status=0, changed_only=False, protected=(),
                junit_report=None):
        cmd = [sys.executable, CLI, "compare-routing", *webhooks, "--before", self.before, "--after", self.after]
        if gate is not None:
            cmd.extend(["--fail-on", gate])
        cmd.extend(f"--protect-receiver={name}" for name in protected)
        if fmt is not None:
            cmd.extend(["--format", fmt])
        if amtool is not None:
            cmd.extend(["--amtool", amtool])
        if changed_only:
            cmd.append("--changed-only")
        if junit_report is not None:
            cmd.extend(["--junit-report", junit_report])
        result = subprocess.run(cmd, cwd=self.root, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, status, f"{result.stdout}\n{result.stderr}")
        if status == 2:
            self.assertEqual(result.stdout, "")
            self.assertTrue(result.stderr.strip())
        return result

    def stub(self, body):
        path = self.root / "amtool test helper"
        path.write_text(f"#!{sys.executable}\n" + body, encoding="utf-8")
        path.chmod(0o700)
        return path

    @unittest.skipUnless(AMTOOL and HAS_YAML, "needs amtool and PyYAML")
    def test_each_webhook_keeps_its_own_alerts_paths_and_receiver_differences(self):
        self.config(self.before, {"a": ["desk"], "b": ["retired", "desk", "old"], "c": ["desk", "log", "desk"]})
        self.config(self.after, {"a": ["page", "desk"], "b": ["new", "desk"], "c": ["log", "desk"]})
        added = {"alertname": "PaymentLate", "team": "a"}
        replaced = {"team": "b"}
        unchanged = {"team": "c"}
        self.webhook(self.first, [added, replaced, unchanged])
        self.webhook(self.second, [{k: added[k] for k in reversed(added)}, {}])
        for gate in ("any-change", "removal"):
            with self.subTest(gate=gate):
                report = json.loads(self.run_cli(self.first, self.second, gate=gate, status=1).stdout)
                addition = {
                    "index": 1, "labels": added, "before_receivers": ["desk"], "after_receivers": ["desk", "page"],
                    "added_receivers": ["page"], "removed_receivers": [], "changed": True, "passed": gate == "removal",
                }
                self.assertEqual(report, {
                    "schema_version": 1, "fail_on": gate, "passed": False,
                    "before": self.source(self.before), "after": self.source(self.after),
                    "summary": {"alerts": 5, "changed": 3, "removed_from": 1},
                    "webhooks": [
                        {**self.source(self.first), "alerts": [
                            addition,
                            {"index": 2, "labels": replaced, "before_receivers": ["desk", "old", "retired"],
                             "after_receivers": ["desk", "new"], "added_receivers": ["new"],
                             "removed_receivers": ["old", "retired"], "changed": True, "passed": False},
                            {"index": 3, "labels": unchanged, "before_receivers": ["desk", "log"],
                             "after_receivers": ["desk", "log"], "added_receivers": [], "removed_receivers": [],
                             "changed": False, "passed": True},
                        ]},
                        {**self.source(self.second), "alerts": [
                            addition,
                            {"index": 2, "labels": {}, "before_receivers": ["fallback"], "after_receivers": ["fallback"],
                             "added_receivers": [], "removed_receivers": [], "changed": False, "passed": True},
                        ]},
                    ],
                })

    @unittest.skipUnless(AMTOOL and HAS_YAML, "needs amtool and PyYAML")
    def test_pure_addition_passes_removal_gate_and_fails_the_default_gate(self):
        self.config(self.before, {"payments": ["oncall"]})
        self.config(self.after, {"payments": ["triage", "oncall"]})
        self.webhook(self.first, [{"team": "payments"}])
        self.assertEqual(json.loads(self.run_cli(self.first, status=1).stdout)["fail_on"], "any-change")
        allowed = json.loads(self.run_cli(self.first, gate="removal").stdout)
        self.assertTrue(allowed["passed"])
        self.assertEqual(allowed["summary"], {"alerts": 1, "changed": 1, "removed_from": 0})
        markdown = unescape(self.run_cli(self.first, fmt=None, status=1).stdout)
        for value in ("oncall", "triage", self.first):
            self.assertIn(value, markdown)

    @unittest.skipUnless(AMTOOL and HAS_YAML, "needs amtool and PyYAML")
    def test_protected_removal_counts_each_affected_alert_and_keeps_unprotected_deltas(self):
        primary, backup = "--pager.*", " SRE 당직 "
        old = {"red": [primary, backup, "audit"], "blue": [primary, backup], "green": ["audit"]}
        new = {"red": ["desk"], "blue": [primary, backup], "green": ["log"]}
        self.config(self.before, old)
        self.config(self.after, new)
        self.webhook(self.first, [{"team": "red"}, {"team": "green"}])
        self.webhook(self.second, [{"team": "blue"}])
        names = [primary, backup, primary]
        report = json.loads(self.run_cli(self.first, self.second, gate="protected-removal",
                                         protected=names, status=1).stdout)
        self.assertFalse(report["passed"])
        self.assertEqual(report["protected_receivers"], sorted({primary, backup}))
        self.assertEqual(report["summary"], {"alerts": 3, "changed": 2, "removed_from": 2, "protected_losses": 1})
        red, green = report["webhooks"][0]["alerts"]
        blue, = report["webhooks"][1]["alerts"]
        self.assertFalse(red["passed"])
        self.assertEqual(red["removed_protected_receivers"], sorted({primary, backup}))
        self.assertEqual(red["removed_receivers"], sorted({primary, backup, "audit"}))
        self.assertTrue(green["passed"])
        self.assertEqual(green["removed_protected_receivers"], [])
        self.assertEqual(green["removed_receivers"], ["audit"])
        self.assertEqual(green["added_receivers"], ["log"])
        self.assertTrue(blue["passed"])
        self.assertEqual(blue["removed_protected_receivers"], [])
        self.assertEqual(blue["after_receivers"], sorted({primary, backup}))

        markdown = unescape(self.run_cli(self.first, self.second, fmt="markdown", gate="protected-removal",
                                         protected=names, status=1, changed_only=True).stdout)
        self.assertIn("1 of 3 alerts lost a protected receiver", markdown)
        self.assertIn("| Protected receivers lost |", markdown)
        self.assertIn(primary, markdown)
        self.assertIn(backup, markdown)
        self.assertIn("| Fail |", markdown)
        self.assertIn("| Pass |", markdown)
        self.assertNotIn('"team": "blue"', markdown)

    @unittest.skipUnless(AMTOOL and HAS_YAML, "needs amtool and PyYAML")
    def test_protected_receivers_must_each_be_exercised_by_the_baseline(self):
        self.config(self.before, {"red": ["pager"], "blue": ["idle"]})
        self.config(self.after, {"red": ["pager", "only proposed"]})
        self.webhook(self.first, [{"team": "red"}])
        for name in ("idle", "only proposed", "PAGER", "p*"):
            with self.subTest(name=name):
                result = self.run_cli(self.first, gate="protected-removal", protected=["pager", name], status=2)
                self.assertIn(name, result.stderr)
        self.run_cli(self.first, gate="protected-removal", status=2)
        for gate in (None, "any-change", "removal"):
            with self.subTest(gate=gate):
                self.run_cli(self.first, gate=gate, protected=["pager"], status=2)

    @unittest.skipUnless(AMTOOL and HAS_YAML and shutil.which("git"), "needs amtool, PyYAML and git")
    def test_pinned_capture_directory_permits_retiring_an_unprotected_receiver(self):
        (self.root / "incidents").mkdir()
        capture = "incidents/page.json"
        self.webhook(capture, [{"team": "red"}])
        self.config(self.before, {"red": ["pager", "old chat"]})
        self.config(self.after, {"red": ["pager"]})

        def git(*args):
            return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com",
                                            "-c", "commit.gpgsign=false", *args], cwd=self.root, text=True).strip()

        git("init", "--quiet")
        git("add", "--", "incidents")
        git("commit", "-qm", "Save the alert that exercises the pager")
        base = git("rev-parse", "HEAD")
        (self.root / capture).unlink()
        selection = ("--webhook-ref", base, "--webhook-dir", "incidents")
        report = json.loads(self.run_cli(*selection, gate="protected-removal", protected=["pager"]).stdout)
        self.assertTrue(report["passed"])
        self.assertEqual(report["webhook_directory"], {"path": "incidents", "files": 1, "commit": base})
        self.assertEqual(report["summary"], {"alerts": 1, "changed": 1, "removed_from": 1, "protected_losses": 0})
        alert, = report["webhooks"][0]["alerts"]
        self.assertEqual(alert["removed_receivers"], ["old chat"])
        self.assertEqual(alert["removed_protected_receivers"], [])
        self.assertTrue(alert["passed"])
        self.run_cli(*selection, gate="removal", status=1)

    @unittest.skipUnless(AMTOOL and HAS_YAML, "needs amtool and PyYAML")
    def test_changed_markdown_keeps_capture_provenance_counts_and_alert_indexes(self):
        self.config(self.before, {"payments": ["oncall"]})
        self.config(self.after, {"payments": ["oncall", "audit"]})
        self.webhook(self.first, [{"alertname": "UnchangedOne"}, {"alertname": "Changed", "team": "payments"}])
        self.webhook(self.second, [{"alertname": "UnchangedTwo"}])
        for gate, status in (("any-change", 1), ("removal", 0)):
            with self.subTest(gate=gate):
                result = self.run_cli(self.first, self.second, gate=gate, fmt=None, status=status, changed_only=True)
                report = unescape(result.stdout)
                for text in ("1 of 3 alerts changed receivers", "1/2 alerts changed receivers",
                             "0/1 alerts changed receivers", '| 2 | <code>{"alertname": "Changed"'):
                    self.assertIn(text, report)
                for path in (self.first, self.second):
                    self.assertIn(path, report)
                    self.assertIn(self.source(path)["sha256"], report)
                self.assertNotIn("UnchangedOne", report)
                self.assertNotIn("UnchangedTwo", report)
        unchanged = self.run_cli(self.second, fmt=None, changed_only=True)
        self.assertIn("0 of 1 alert changed receivers", unchanged.stdout)
        self.assertNotIn("| Alert | Labels |", unchanged.stdout)

    def test_changed_only_requires_markdown(self):
        result = self.run_cli(self.first, changed_only=True, status=2)
        self.assertIn("--changed-only requires Markdown output", result.stderr)

    @unittest.skipUnless(AMTOOL and HAS_YAML, "needs amtool and PyYAML")
    def test_junit_uses_each_gates_verdict_and_preserves_repeated_captures(self):
        pager, audit = "당직 <pager>", "audit & log"
        self.config(self.before, {"pages": [pager, audit], "warnings": ["desk"]})
        self.config(self.after, {"pages": [pager], "warnings": ["desk", "chat"]})
        common = {"alertname": "Queue <backlog> & retries"}
        self.webhook(self.first, [{**common, "team": "pages"}, {**common, "team": "warnings"}])
        self.webhook(self.second, [{}])
        modes = (("any-change", (), [True, True]), ("removal", (), [True, False]),
                 ("protected-removal", [pager], [False, False]), ("protected-removal", [audit], [True, False]))
        for gate, names, first_failures in modes:
            with self.subTest(gate=gate, names=names):
                xml = self.root / "routing.xml"
                paths = [self.first, self.second, self.first]
                result = self.run_cli(*paths, gate=gate, protected=names, status=int(any(first_failures)),
                                      junit_report=xml)
                machine = json.loads(result.stdout)
                root = ElementTree.fromstring(xml.read_bytes())
                xml.unlink()
                expected = [*first_failures, False, *first_failures]
                self.assertEqual(root.tag, "testsuites")
                self.assertEqual((root.get("tests"), root.get("failures")), ("5", str(sum(expected))))
                self.assertEqual([suite.get("name") for suite in root.findall("testsuite")], paths)
                cases = root.findall("./testsuite/testcase")
                self.assertEqual([case.find("failure") is not None for case in cases], expected)
                self.assertEqual(len({(case.get("classname"), case.get("name")) for case in cases}), 5)
                self.assertIn(common["alertname"], cases[0].get("name"))
                for suite, capture in zip(root.findall("testsuite"), machine["webhooks"], strict=True):
                    self.assertEqual(int(suite.get("tests")), len(capture["alerts"]))
                    self.assertEqual(int(suite.get("failures")), sum(not r["passed"] for r in capture["alerts"]))
                    props = {p.get("name"): p.get("value") for p in suite.findall("properties/property")}
                    self.assertEqual(props["fail_on"], gate)
                    self.assertEqual(props["webhook.path"], capture["path"])
                    self.assertEqual(props["webhook.sha256"], capture["sha256"])
                    if names:
                        self.assertEqual(json.loads(props["protected_receivers"]), names)
                diagnostic = json.loads(cases[0].findtext("failure" if first_failures[0] else "system-out"))
                self.assertEqual(diagnostic["removed_receivers"], [audit])
                self.assertEqual(diagnostic["after_receivers"], [pager])
                if not first_failures[1]:
                    self.assertEqual(json.loads(cases[1].findtext("system-out"))["added_receivers"], ["chat"])

    @unittest.skipUnless(AMTOOL and HAS_YAML, "needs amtool and PyYAML")
    def test_changed_only_markdown_keeps_identical_full_junit_sidecar_and_stdout(self):
        self.config(self.after, {"red": ["oncall"]})
        self.webhook(self.first, [{"alertname": "PreviouslyQuiet"}, {"alertname": "Redirected", "team": "red"}])
        xml = self.root / "routing.xml"
        markdown = self.run_cli(self.first, fmt="markdown", changed_only=True, junit_report=xml, status=1).stdout
        self.assertNotIn("PreviouslyQuiet", markdown)
        self.assertIn("Redirected", markdown)
        stdout = self.run_cli(self.first, fmt="junit", status=1).stdout
        self.assertEqual(stdout.encode("utf-8"), xml.read_bytes())
        names = [case.get("name") for case in ElementTree.fromstring(stdout).findall(".//testcase")]
        self.assertEqual(len(names), 2)
        self.assertIn("PreviouslyQuiet", names[0])
        self.assertIn("Redirected", names[1])

    @unittest.skipUnless(AMTOOL and HAS_YAML, "needs amtool and PyYAML")
    def test_junit_input_and_output_errors_leave_no_partial_result(self):
        xml = self.root / "occupied.xml"
        xml.write_bytes(b"previous run")
        self.run_cli(self.first, junit_report=xml, status=2)
        self.assertEqual(xml.read_bytes(), b"previous run")
        xml.unlink()
        self.run_cli(self.first, fmt="markdown", junit_report=self.root / "absent" / xml.name, status=2)
        (self.root / self.second).write_text("not a webhook")
        self.run_cli(self.first, self.second, fmt="junit", junit_report=xml, status=2)
        self.assertFalse(xml.exists())
        self.run_cli(self.first, amtool=self.root / "missing amtool", junit_report=xml, status=2)
        self.run_cli(self.first, fmt="junit", changed_only=True, junit_report=xml, status=2)
        self.assertFalse(xml.exists())

    @unittest.skipUnless(AMTOOL and HAS_YAML and os.name == "posix" and os.fsdecode(b"\xff") == "\udcff",
                         "needs amtool, PyYAML and POSIX surrogateescape")
    def test_junit_ids_remain_unique_after_xml_character_replacement(self):
        paths = [os.fsdecode(b"capture-\xff-\x01-<&>.json"), "capture-\ufffd-\ufffd-<&>.json"]
        for path in paths:
            self.webhook(path, [{"alertname": "Latency <p99>"}])
        xml = self.run_cli(*paths, fmt="junit").stdout
        self.assertNotIn("\x01", xml)
        cases = ElementTree.fromstring(xml).findall("./testsuite/testcase")
        self.assertEqual(len(cases), 2)
        self.assertEqual(len({(case.get("classname"), case.get("name")) for case in cases}), 2)
        self.assertTrue(all("<&>" in case.get("classname") for case in cases))

    @unittest.skipUnless(AMTOOL and HAS_YAML, "needs amtool and PyYAML")
    def test_byte_identical_invalid_configs_still_need_native_validation(self):
        self.config(self.before, {}, fallback="declared")
        config = json.loads((self.root / self.before).read_bytes())
        config["route"]["receiver"] = "undeclared"
        invalid = json.dumps(config).encode()
        for path in (self.before, self.after):
            (self.root / path).write_bytes(invalid)
        self.assertIn("undeclared", self.run_cli(self.first, status=2).stderr)

    @unittest.skipUnless(AMTOOL and HAS_YAML and os.name == "posix" and os.fsdecode(b"\xff") == "\udcff",
                         "needs amtool, PyYAML and POSIX surrogateescape")
    def test_json_round_trips_a_non_utf8_webhook_filename(self):
        filename = os.fsdecode(b"webhook-\xff.json")
        self.webhook(filename, [{}])
        report = json.loads(self.run_cli(filename).stdout)
        webhook, = report["webhooks"]
        self.assertEqual(webhook["path"], filename)
        self.assertEqual(webhook["sha256"], self.source(filename)["sha256"])

    @unittest.skipUnless(HAS_YAML and os.name == "posix", "needs PyYAML and a script executable")
    def test_sources_are_snapshotted_and_twin_alerts_share_each_native_evaluation(self):
        labels = {"service": "payment", "zone": "east"}
        paths = (self.before, self.after, self.first, self.second)
        log = self.root / "evaluations.txt"
        engine = self.stub(
            "from pathlib import Path\nimport json, sys\n"
            f"originals = {[str(self.root / path) for path in paths]!r}\n"
            "for name in originals:\n"
            "    Path(name).write_bytes(b'edited after comparison began')\n"
            "config = next(arg.split('=', 1)[1] for arg in sys.argv if arg.startswith('--config.file='))\n"
            "receiver = json.loads(Path(config).read_bytes())['route']['receiver']\n"
            f"with Path({str(log)!r}).open('a') as calls:\n"
            "    print(receiver, file=calls)\n"
            "print(receiver)\n"
        )
        for identical in (False, True):
            with self.subTest(identical=identical):
                self.config(self.before, {}, fallback="desk")
                self.config(self.after, {}, fallback="desk" if identical else "page")
                self.webhook(self.first, [labels, {}])
                self.webhook(self.second, [{k: labels[k] for k in reversed(labels)}])
                sources = [self.source(path) for path in paths]
                log.write_text("", encoding="utf-8")
                xml = self.root / f"batch-{identical}.xml"
                report = json.loads(self.run_cli(self.first, self.second, amtool=engine, junit_report=xml,
                                                 status=0 if identical else 1).stdout)
                self.assertEqual(ElementTree.parse(xml).getroot().get("tests"), "3")
                self.assertEqual([report["before"], report["after"]], sources[:2])
                self.assertEqual([{k: part[k] for k in ("path", "sha256")} for part in report["webhooks"]], sources[2:])
                self.assertEqual([r["labels"] for part in report["webhooks"] for r in part["alerts"]], [labels, {}, labels])
                self.assertEqual(report["summary"], {"alerts": 3, "changed": 0 if identical else 3,
                                                     "removed_from": 0 if identical else 3})
                self.assertEqual(Counter(log.read_text().splitlines()), {"desk": 2} if identical else {"desk": 2, "page": 2})

    @unittest.skipUnless(HAS_YAML and os.name == "posix", "needs PyYAML and a script executable")
    def test_invalid_later_webhook_and_failed_native_evaluation_do_not_leak_partial_results(self):
        self.config(self.before, {}, fallback="old")
        self.config(self.after, {}, fallback="new")
        engine = self.stub(
            "import json, sys\nfrom pathlib import Path\n"
            "config = next(arg.split('=', 1)[1] for arg in sys.argv if arg.startswith('--config.file='))\n"
            "receiver = json.loads(Path(config).read_bytes())['route']['receiver']\n"
            "if receiver == 'new' and any('last_alert' in arg for arg in sys.argv):\n"
            "    sys.exit('stopped on the last alert')\n"
            "print(receiver)\n"
        )
        (self.root / self.second).write_text('{"alerts": [{"labels": {}}], "truncatedAlerts": 1}')
        self.assertIn("truncat", self.run_cli(self.first, self.second, amtool=engine, status=2).stderr.lower())
        self.webhook(self.second, [{"id": "last_alert"}])
        self.assertIn("stopped on the last alert", self.run_cli(self.first, self.second, amtool=engine, status=2).stderr)
        self.run_cli(self.first, amtool=self.root / "missing amtool", status=2)
        self.run_cli(self.first, gate="misspelled", amtool=engine, status=2)


if __name__ == "__main__":
    unittest.main()
