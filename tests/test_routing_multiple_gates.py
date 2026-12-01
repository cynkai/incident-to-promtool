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
INTEGRATION = "integration-removal"
DUPLICATE = "duplicate-match-increase"
PROTECTED = "protected-removal"
ALL_GATES = (DUPLICATE, PROTECTED, INTEGRATION, "removal", "any-change")
PRIVATE_ENDPOINT = "https://example.invalid/internal-webhook-token"


@unittest.skipUnless(AMTOOL and importlib.util.find_spec("yaml"), "needs amtool and PyYAML")
class MultipleRoutingGateTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.capture("both", "integration", "duplicate", "addition", "unaffected")
        self.config("before.yml", {"both": ["pager", "desk"], "integration": ["hook"],
                                   "duplicate": ["log"], "addition": ["desk"]}, hook_url=PRIVATE_ENDPOINT)
        self.config("after.yml", {"both": ["desk", "desk"], "integration": ["hook"],
                                  "duplicate": ["log", "log"], "addition": ["desk", "pager"]})

    def capture(self, *teams):
        alerts = [{"labels": {"team": team}} for team in teams]
        (self.root / "webhook.json").write_text(json.dumps({"alerts": alerts}), encoding="utf-8")

    def config(self, path, routes, *, hook_url=None):
        children = [{"receiver": name, "matchers": [f'team="{team}"'], "continue": True}
                    for team, names in routes.items() for name in names]
        receivers = [{"name": name} for name in sorted({"triage", *(r["receiver"] for r in children)})]
        if hook_url is not None:
            next(r for r in receivers if r["name"] == "hook")["webhook_configs"] = [{"url": hook_url}]
        data = {"route": {"receiver": "triage", "routes": children}, "receivers": receivers}
        (self.root / path).write_text(json.dumps(data), encoding="utf-8")

    def compare(self, gates, *options, status, amtool=AMTOOL, fmt="json"):
        flags = [arg for gate in gates for arg in ("--fail-on", gate)]
        result = subprocess.run([sys.executable, CLI, "compare-routing", "webhook.json", "--before", "before.yml",
                                 "--after", "after.yml", "--amtool", amtool, "--format", fmt, *flags, *options],
                                cwd=self.root, capture_output=True, text=True, timeout=30)
        self.assertNotIn(PRIVATE_ENDPOINT, result.stdout + result.stderr)
        self.assertEqual(result.returncode, status, result.stderr or result.stdout)
        if status == 2:
            self.assertEqual(result.stdout, "")
            self.assertTrue(result.stderr.strip())
        return result

    def test_five_gates_report_per_alert_reasons_and_count_the_union(self):
        gates = (*ALL_GATES[:2], DUPLICATE, *ALL_GATES[2:])
        report = json.loads(self.compare(gates, "--protect-receiver", "pager", status=1).stdout)
        self.assertEqual(report["schema_version"], 2)
        self.assertEqual(report["fail_on"], list(ALL_GATES))
        self.assertFalse(report["passed"])
        self.assertEqual(report["protected_receivers"], ["pager"])
        self.assertEqual(report["summary"], {
            "alerts": 5, "changed": 2, "removed_from": 1, "protected_losses": 1, "integration_reductions": 1,
            "integration_failures": 2, "duplicate_match_increases": 2, "failed_alerts": 4,
        })
        rows = report["webhooks"][0]["alerts"]
        self.assertEqual([r["failed_gates"] for r in rows],
                         [list(ALL_GATES), [INTEGRATION], [DUPLICATE], ["any-change"], []])
        self.assertEqual([r["passed"] for r in rows], [False, False, False, False, True])
        self.assertEqual(rows[0]["removed_protected_receivers"], ["pager"])
        self.assertEqual(rows[0]["duplicate_match_increases"], [{"receiver": "desk", "before": 1, "after": 2}])
        self.assertEqual(rows[1]["before_match_counts"], rows[1]["after_match_counts"])
        self.assertEqual(rows[1]["integration_reductions"],
                         [{"receiver": "hook", "integration": "webhook_configs", "before": 1, "after": 0}])

    def test_earlier_failure_is_retained_when_the_final_gate_passes(self):
        self.capture("integration")
        report = json.loads(self.compare((INTEGRATION, DUPLICATE), status=1).stdout)
        row, = report["webhooks"][0]["alerts"]
        self.assertEqual(row["failed_gates"], [INTEGRATION])
        self.assertEqual(report["summary"]["failed_alerts"], 1)
        self.assertEqual(report["summary"]["duplicate_match_increases"], 0)
        self.assertNotIn("protected_losses", report["summary"])
        self.assertNotIn("removed_protected_receivers", row)
        other = json.loads(self.compare(("any-change", "removal"), status=0).stdout)
        row, = other["webhooks"][0]["alerts"]
        self.assertEqual(other["summary"], {"alerts": 1, "changed": 0, "removed_from": 0, "failed_alerts": 0})
        self.assertTrue(other["passed"])
        self.assertEqual(row["failed_gates"], [])
        self.assertTrue({"before_match_counts", "integration_reductions"}.isdisjoint(row))

    def test_duplicate_flags_preserve_single_gate_output(self):
        self.capture("integration")
        for fmt in ("json", "junit", "markdown"):
            with self.subTest(fmt=fmt):
                single = self.compare((INTEGRATION,), fmt=fmt, status=1).stdout
                repeated = self.compare((INTEGRATION, INTEGRATION), fmt=fmt, status=1).stdout
                self.assertEqual(single, repeated)
                if fmt == "json":
                    report = json.loads(repeated)
                    self.assertEqual((report["schema_version"], report["fail_on"]), (1, INTEGRATION))
                    self.assertNotIn("failed_alerts", report["summary"])
                    self.assertNotIn("failed_gates", report["webhooks"][0]["alerts"][0])

    def test_invalid_combination_or_native_config_leaves_no_report(self):
        junit = self.root / "routing.xml"
        for gates, options, diagnostic in (
            ((PROTECTED, DUPLICATE), (), "--protect-receiver"),
            ((DUPLICATE, "removal"), ("--protect-receiver", "pager"), "protected-removal"),
            ((INTEGRATION, PROTECTED), ("--protect-receiver", "unused"), "unused"),
            ((INTEGRATION, "misspelled"), (), "misspelled"),
        ):
            with self.subTest(gates=gates, options=options):
                result = self.compare(gates, *options, "--junit-report", junit, status=2)
                self.assertIn(diagnostic, result.stderr)
                self.assertFalse(junit.exists())
        self.config("after.yml", {"integration": ["hook"]}, hook_url=PRIVATE_ENDPOINT + "%zz")
        self.compare((INTEGRATION, DUPLICATE), "--junit-report", junit, status=2)
        self.assertFalse(junit.exists())

    @unittest.skipUnless(os.name == "posix", "needs a script executable")
    def test_multiple_gates_reuse_native_results_for_repeated_alerts_and_identical_configs(self):
        self.capture("both", "unaffected", "both")
        wrapper = self.root / "counting-amtool"
        log = self.root / "invocations"
        wrapper.write_text(f"#!{sys.executable}\nimport os, sys\n"
                           f"with open({str(log)!r}, 'a') as log:\n    print(sys.argv[-1], file=log)\n"
                           f"os.execv({AMTOOL!r}, [{AMTOOL!r}, *sys.argv[1:]])\n", encoding="utf-8")
        wrapper.chmod(0o700)
        self.compare((DUPLICATE,), status=1, amtool=wrapper)
        single = log.read_text().splitlines()
        self.assertEqual(len(single), 4)
        log.unlink()
        report = json.loads(self.compare(ALL_GATES, "--protect-receiver", "pager", status=1, amtool=wrapper).stdout)
        self.assertEqual(log.read_text().splitlines(), single)
        self.assertEqual(report["summary"]["failed_alerts"], 2)
        log.unlink()
        shutil.copyfile(self.root / "before.yml", self.root / "after.yml")
        report = json.loads(self.compare(ALL_GATES, "--protect-receiver", "pager", status=0, amtool=wrapper).stdout)
        self.assertEqual(len(log.read_text().splitlines()), 2)
        self.assertEqual(report["summary"]["failed_alerts"], 0)

    @unittest.skipUnless(shutil.which("git"), "needs Git")
    def test_repeated_gates_use_the_requested_git_inputs(self):
        def git(*args):
            return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                                            "-c", "commit.gpgsign=false", *args], cwd=self.root, text=True).strip()

        git("init", "--quiet")
        git("add", "before.yml", "webhook.json")
        git("commit", "-qm", "baseline and incident capture")
        git("add", "after.yml")
        git("commit", "-qm", "proposed config")
        for name in ("before.yml", "after.yml", "webhook.json"):
            (self.root / name).unlink()
        report = json.loads(self.compare((INTEGRATION, DUPLICATE), "--before-ref", "HEAD^", "--after-ref", "HEAD",
                                         "--webhook-ref", "HEAD^", status=1).stdout)
        self.assertEqual(report["before"]["commit"], git("rev-parse", "HEAD^"))
        self.assertEqual(report["after"]["commit"], git("rev-parse", "HEAD"))
        self.assertEqual(report["webhooks"][0]["commit"], report["before"]["commit"])
        self.assertEqual(report["summary"]["failed_alerts"], 3)
