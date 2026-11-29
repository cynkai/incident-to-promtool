import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


CLI = Path(__file__).resolve().parents[1] / "incident_to_promtool.py"
AMTOOL = shutil.which(os.environ.get("AMTOOL", "amtool"))
HAS_YAML = importlib.util.find_spec("yaml") is not None


def matcher(name, value):
    return json.dumps(name, ensure_ascii=False) + "=" + json.dumps(value, ensure_ascii=False)


class AlertmanagerRoutingTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.webhook = self.root / "captured alerts.json"
        self.config = self.root / "Alertmanager config.yml"
        self.write_config()
        self.write_webhook({"alerts": [{"labels": {"alertname": "QueueGrowing"}}]})

    def write_config(self, routes=(), names=()):
        route = {"receiver": "fallback"}
        if routes:
            route["routes"] = routes
        config = {"route": route, "receivers": [{"name": name} for name in ("fallback", *names)]}
        self.config.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")

    def write_webhook(self, data):
        self.webhook.write_text(json.dumps(data), encoding="utf-8")

    def make_amtool(self, body):
        path = self.root / "amtool stub"
        path.write_text(f"#!{sys.executable}\n" + body, encoding="utf-8")
        path.chmod(0o700)
        return path

    def check(self, *expected, amtool=AMTOOL, fmt="json", status=0, no_site=False, env=None):
        python = [sys.executable, "-S"] if no_site else [sys.executable]
        args = [*python, CLI, "check-routing", self.webhook, "--config", self.config]
        for name in expected:
            args.extend(["--expect-receiver", name])
        if fmt is not None:
            args.extend(["--format", fmt])
        if amtool is not None:
            args.extend(["--amtool", amtool])
        result = subprocess.run(args, cwd=self.root, env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, status, f"{result.stdout}\n{result.stderr}")
        if status == 2:
            self.assertEqual(result.stdout, "")
            self.assertTrue(result.stderr.strip())
        return result

    @unittest.skipUnless(AMTOOL and HAS_YAML, "needs amtool and PyYAML")
    def test_continued_routes_match_the_exact_receiver_set_for_each_firing_or_resolved_alert(self):
        audit = " audit notifications "
        page = "결제 당직"
        matchers = ['team="payments"']
        self.write_config([
            {"receiver": page, "matchers": matchers, "continue": True},
            {"receiver": audit, "matchers": matchers, "continue": True},
            {"receiver": page, "matchers": matchers},
        ], [page, audit])
        first = {"team": "payments", "alertname": "PaymentStalled"}
        second = {"team": "payments", "alertname": "QueueHigh"}
        webhook = {
            "version": "4", "status": "firing", "truncatedAlerts": 0,
            "receiver": "obsolete group receiver", "commonLabels": {"team": "different"},
            "alerts": [{"status": "firing", "labels": first}, {"status": "resolved", "labels": second}],
        }
        self.write_webhook(webhook)
        originals = (self.config.read_bytes(), self.webhook.read_bytes())
        receivers = sorted([page, audit])
        rows = [
            {"index": 1, "labels": first, "receivers": receivers, "passed": True},
            {"index": 2, "labels": second, "receivers": receivers, "passed": True},
        ]
        expected = {"schema_version": 1, "passed": True, "expected_receivers": receivers, "alerts": rows}
        self.assertEqual(json.loads(self.check(page, audit, page).stdout), expected)
        self.assertEqual(originals, (self.config.read_bytes(), self.webhook.read_bytes()))

        # A missing receiver and an unexpected extra receiver must both fail.
        report = json.loads(self.check(page, status=1).stdout)
        self.assertEqual([row["passed"] for row in report["alerts"]], [False, False])
        webhook["alerts"].insert(0, {"status": "resolved", "labels": {}})
        self.write_webhook(webhook)
        expected["passed"] = False
        for row in rows:
            row["index"] += 1
        rows.insert(0, {"index": 1, "labels": {}, "receivers": ["fallback"], "passed": False})
        self.assertEqual(json.loads(self.check(audit, page, status=1).stdout), expected)
        markdown = self.check("unconfigured destination", fmt=None, status=1).stdout
        for name in ("unconfigured destination", "fallback", page):
            self.assertIn(name, markdown)

    @unittest.skipUnless(AMTOOL and HAS_YAML, "needs amtool and PyYAML")
    def test_literal_matchers_preserve_special_utf8_names_and_values(self):
        labels = {
            '--한글 "키"': 'literal, candidate=~".*"\nsecond line\t\\path',
            "region": " 경상도 🌏 ", "mode": "--config.file=bogus",
        }
        self.write_config([
            {"receiver": "exact", "matchers": [matcher(key, value) for key, value in labels.items()]},
        ], ["exact"])
        near = {**labels, "region": labels["region"].strip()}
        self.write_webhook({"alerts": [{"labels": near}, {"labels": labels}]})
        report = json.loads(self.check("exact", status=1).stdout)
        self.assertEqual(report["alerts"], [
            {"index": 1, "labels": near, "receivers": ["fallback"], "passed": False},
            {"index": 2, "labels": labels, "receivers": ["exact"], "passed": True},
        ])

    @unittest.skipUnless(HAS_YAML and os.name == "posix", "needs PyYAML and a script executable")
    def test_engine_failure_after_first_alert_returns_no_partial_report(self):
        log = self.root / "calls.txt"
        stub = self.make_amtool(
            "import pathlib, sys\n"
            "if 'test' in sys.argv:\n"
            "    late = any('second_alert' in arg for arg in sys.argv)\n"
            f"    with pathlib.Path({os.fspath(log)!r}).open('a') as log:\n"
            "        print('second' if late else 'first', file=log)\n"
            "    if late:\n"
            "        sys.exit('routing engine failed on second alert')\n"
            "    print('fallback')\n"
        )
        self.write_webhook({"alerts": [{"labels": {"id": "first_alert"}}, {"labels": {"id": "second_alert"}}]})
        result = self.check("fallback", amtool=stub, status=2)
        self.assertIn("second", result.stderr)
        self.assertEqual(log.read_text().splitlines(), ["first", "second"])

    @unittest.skipUnless(AMTOOL and HAS_YAML, "needs amtool and PyYAML")
    def test_engine_loads_the_first_configuration_document_and_validates_its_routes(self):
        valid = self.config.read_text(encoding="utf-8")
        self.config.write_text(valid + "\n---\nunused: [\n", encoding="utf-8")
        report = json.loads(self.check("fallback").stdout)
        self.assertTrue(report["passed"])

        self.write_config([{"receiver": "undeclared", "matchers": ['team="ops"']}])
        with self.config.open("a", encoding="utf-8") as file:
            file.write("\n---\n" + valid)
        result = self.check("fallback", status=2)
        self.assertIn("undeclared", result.stderr)

    @unittest.skipUnless(AMTOOL and HAS_YAML, "needs amtool and PyYAML")
    def test_broken_user_amtool_defaults_do_not_affect_the_local_routing_check(self):
        home = self.root / "user"
        xdg = self.root / "xdg"
        for base in (home / ".config", xdg):
            defaults = base / "amtool" / "config.yml"
            defaults.parent.mkdir(parents=True)
            defaults.write_text("broken: [\n", encoding="utf-8")
        env = {**os.environ, "HOME": str(home), "XDG_CONFIG_HOME": str(xdg)}
        result = json.loads(self.check("fallback", env=env).stdout)
        self.assertTrue(result["passed"])
        self.assertEqual(result["alerts"][0]["receivers"], ["fallback"])

    @unittest.skipUnless(HAS_YAML and os.name == "posix", "needs PyYAML and a script executable")
    def test_invalid_webhook_or_ambiguous_receiver_never_emits_a_verdict(self):
        noop = self.make_amtool("print('fallback')\n")
        valid = {"alerts": [{"labels": {}}]}
        for webhook, hint in [
            ({**valid, "version": 4}, "version"),
            ({**valid, "truncatedAlerts": 1}, "truncat"),
            ({**valid, "truncatedAlerts": False}, "truncat"),
            ({"alerts": []}, "alerts"),
            ({"alerts": [{"labels": {}}, {"labels": ["invalid"]}]}, "labels"),
            ({"alerts": [{"labels": {"severity": True}}]}, "severity"),
            ({"alerts": [{"labels": {"": "a"}}]}, "label"),
        ]:
            with self.subTest(webhook=webhook):
                self.write_webhook(webhook)
                self.assertIn(hint, self.check("fallback", amtool=noop, status=2).stderr.lower())
        self.write_webhook(valid)
        for name in ("one,two", "first\nsecond", "first\rsecond"):
            with self.subTest(name=name):
                self.write_config(names=[name])
                self.assertIn("receiver", self.check("fallback", amtool=noop, status=2).stderr.lower())

    def test_dependency_and_usage_errors_are_distinct_from_a_routing_mismatch(self):
        self.check("fallback", amtool=self.root / "missing tool", status=2)
        self.check(amtool=self.root / "missing tool", status=2)
        missing = self.check("fallback", amtool=sys.executable, no_site=True, status=2)
        self.assertIn("PyYAML", missing.stderr)


if __name__ == "__main__":
    unittest.main()
