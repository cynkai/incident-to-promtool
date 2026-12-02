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


class RoutingDemoTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.work = self.root / "outside checkout"
        self.work.mkdir()
        self.scratch = self.root / "temporary files"
        self.scratch.mkdir()

    def cli(self, *args, cwd=None, amtool=None, status=0, error=None):
        cwd = cwd or self.work
        env = dict(os.environ, PATH="", PROMTOOL="no-promtool", AMTOOL=amtool or "no-amtool",
                   TMPDIR=os.path.relpath(self.scratch, cwd))
        proc = subprocess.run([sys.executable, CLI, *args], cwd=cwd, env=env, capture_output=True, timeout=30)
        self.assertEqual(proc.returncode, status, proc.stderr.decode(errors="replace"))
        self.assertEqual(list(self.scratch.iterdir()), [])
        if status == 2:
            self.assertEqual(proc.stdout, b"")
            self.assertTrue(proc.stderr.strip())
            if error is not None:
                self.assertIn(error, proc.stderr)
        return proc.stdout

    @unittest.skipUnless(AMTOOL and HAS_YAML, "needs amtool and PyYAML")
    def test_demo_without_promtool_exports_relocatable_routing_comparisons(self):
        binary = os.path.relpath(Path(AMTOOL).resolve(), self.work)
        markdown = self.cli("demo", "--routing", amtool=binary)
        recorded = (CLI.parent / "demo/payment-routing-review.md").read_text(encoding="utf-8")
        self.assertEqual(markdown.decode("utf-8"), recorded)
        self.assertEqual(list(self.work.iterdir()), [])
        for receiver in ("payments-oncall", "payments-audit", "payments-triage"):
            self.assertIn(receiver.encode(), markdown)

        output = self.cli("demo", "--routing", "--amtool", binary, "--output-dir", "routing replay")
        self.assertEqual(output, markdown)
        saved = self.root / "relocated replay"
        (self.work / "routing replay").rename(saved)
        captures = ["page.webhook.json", "warning.webhook.json"]
        self.assertEqual({p.name for p in saved.iterdir()}, {
            *captures, "baseline.yml", "stop.yml", "retire-audit.yml", "with-webhook.yml", "review.md",
            "oncall-lost.json", "oncall-lost.junit.xml", "audit-retired.json", "audit-retired.junit.xml",
            "webhook-lost.json", "webhook-lost.junit.xml", "overlap.yml", "duplicate-match.json", "duplicate-match.junit.xml",
            "combined.json", "combined.junit.xml", "alerts.api.json", "api-capture.json", "api-replay.json",
            "api-replay.junit.xml", "replaced-webhook.yml", "webhook-replaced.json", "webhook-replaced.junit.xml",
            "firing-only.yml", "resolved-webhook-lost.json", "resolved-webhook-lost.junit.xml",
            "grafana.webhook.json", "grafana-capture.json", "grafana-replay.json", "grafana-replay.junit.xml",
            "oncall-delivery.webhook.json", "delivery-capture.json", "delivery-replay.json", "delivery-replay.junit.xml",
        })
        self.assertEqual((saved / "review.md").read_bytes(), markdown)

        for stem, candidate, lost, expected in (("oncall-lost", "stop.yml", "payments-oncall", 1),
                                                ("audit-retired", "retire-audit.yml", "payments-audit", 0)):
            with self.subTest(candidate=candidate):
                actual = self.cli("compare-routing", *captures, "--before", "baseline.yml", "--after", candidate,
                                  "--fail-on", "protected-removal", "--protect-receiver", "payments-oncall",
                                  "--format", "json", "--junit-report", "replayed.xml",
                                  cwd=saved, amtool=str(Path(AMTOOL).resolve()), status=expected)
                self.assertEqual(actual, (saved / (stem + ".json")).read_bytes())
                report = json.loads(actual)
                self.assertEqual(report["summary"], {"alerts": 2, "changed": 1, "removed_from": 1,
                                                     "protected_losses": expected})
                self.assertEqual([w["path"] for w in report["webhooks"]], captures)
                [page], [warning] = [w["alerts"] for w in report["webhooks"]]
                self.assertEqual(page["removed_receivers"], [lost])
                self.assertEqual(warning["after_receivers"], ["payments-triage"])
                self.assertFalse(warning["changed"])
                xml = (saved / (stem + ".junit.xml")).read_bytes()
                self.assertEqual((saved / "replayed.xml").read_bytes(), xml)
                (saved / "replayed.xml").unlink()
                suites = ElementTree.fromstring(xml)
                self.assertEqual((suites.get("tests"), suites.get("failures")), ("2", str(expected)))
                self.assertEqual(len(suites.findall(".//failure")), expected)

        for stem, before, after, gate, counts in (
            ("webhook-lost", "with-webhook.yml", "retire-audit.yml", "integration-removal",
             {"integration_failures": 1, "integration_reductions": 1}),
            ("duplicate-match", "retire-audit.yml", "overlap.yml", "duplicate-match-increase",
             {"duplicate_match_increases": 1}),
        ):
            with self.subTest(gate=gate):
                xml = stem + "-replay.xml"
                replay = self.cli("compare-routing", *captures, "--before", before, "--after", after,
                                  "--fail-on", gate, "--format", "json", "--junit-report", xml,
                                  cwd=saved, amtool=str(Path(AMTOOL).resolve()), status=1)
                self.assertEqual(replay, (saved / (stem + ".json")).read_bytes())
                self.assertEqual(json.loads(replay)["summary"], {"alerts": 2, "changed": 0, "removed_from": 0, **counts})
                self.assertEqual((saved / xml).read_bytes(), (saved / (stem + ".junit.xml")).read_bytes())
        self.assertIn(b"webhook_configs", markdown)
        self.assertIn(b"matched twice", markdown)
        for stem, after, first_gate, second_gate in (
            ("combined", "overlap.yml", "integration-removal", "duplicate-match-increase"),
            ("webhook-replaced", "replaced-webhook.yml", "integration-removal", "webhook-target-removal"),
            ("resolved-webhook-lost", "firing-only.yml", "webhook-target-removal", "resolved-webhook-loss"),
        ):
            with self.subTest(second_gate=second_gate):
                xml = stem + "-replay.xml"
                replay = self.cli("compare-routing", *captures, "--before", "with-webhook.yml", "--after", after,
                                  "--fail-on", first_gate, "--fail-on", second_gate,
                                  "--format", "json", "--junit-report", xml,
                                  cwd=saved, amtool=str(Path(AMTOOL).resolve()), status=1)
                self.assertEqual(replay, (saved / (stem + ".json")).read_bytes())
                self.assertEqual((saved / xml).read_bytes(), (saved / (stem + ".junit.xml")).read_bytes())
                self.assertEqual(json.loads(replay)["summary"]["failed_alerts"], 1)
        self.assertIn(b"1 of 2 alerts fails", markdown)
        for name in ("review.md", "webhook-replaced.json", "webhook-replaced.junit.xml",
                     "resolved-webhook-lost.json", "resolved-webhook-lost.junit.xml"):
            self.assertNotIn(b"example.invalid", (saved / name).read_bytes(), name)
        self.assertIn(b"integration count check passes", markdown)
        self.assertIn(b"send_resolved: false", markdown)
        recovery = json.loads((saved / "resolved-webhook-lost.json").read_bytes())
        self.assertEqual(recovery["summary"], {"alerts": 2, "changed": 0, "removed_from": 0, "failed_alerts": 1,
                                               "webhook_target_failures": 0, "resolved_webhook_failures": 1})
        page, warning = (hook["alerts"][0] for hook in recovery["webhooks"])
        self.assertEqual(page["failed_gates"], ["resolved-webhook-loss"])
        self.assertEqual(page["resolved_webhook_losses"], [{"receiver": "payments-oncall", "before": 1, "after": 0,
                                                           "removed": 1}])
        self.assertTrue(warning["passed"])

        prepared = self.cli("prepare-routing-capture", "alerts.api.json", "--input-format", "alertmanager-api",
                            "--verify-api-receivers", "retire-audit.yml", "--keep-label", "alertname",
                            "--keep-label", "severity", cwd=saved, amtool=str(Path(AMTOOL).resolve()))
        self.assertEqual(prepared, (saved / "api-capture.json").read_bytes())
        self.assertEqual(json.loads(prepared), {"version": "4", "alerts": [
            {"labels": {"alertname": "PaymentErrorsHigh", "severity": severity}} for severity in ("page", "warning")
        ]})
        replay = self.cli("compare-routing", "api-capture.json", "--before", "retire-audit.yml", "--after", "stop.yml",
                          "--fail-on", "protected-removal", "--protect-receiver", "payments-oncall",
                          "--format", "json", "--junit-report", "api-rerun.xml",
                          cwd=saved, amtool=str(Path(AMTOOL).resolve()), status=1)
        self.assertEqual(replay, (saved / "api-replay.json").read_bytes())
        self.assertEqual((saved / "api-rerun.xml").read_bytes(), (saved / "api-replay.junit.xml").read_bytes())
        page, warning = json.loads(replay)["webhooks"][0]["alerts"]
        self.assertEqual(page["removed_protected_receivers"], ["payments-oncall"])
        self.assertTrue(warning["passed"])
        self.assertIn(b"alerts.api.json", markdown)

        prepared = self.cli("prepare-routing-capture", "grafana.webhook.json", "--input-format", "grafana-webhook",
                            "--minimize-labels", "--verify-config", "retire-audit.yml", "--verify-config", "overlap.yml",
                            cwd=saved, amtool=str(Path(AMTOOL).resolve()))
        self.assertEqual(prepared, (saved / "grafana-capture.json").read_bytes())
        self.assertEqual(json.loads(prepared), {"version": "4", "alerts": [
            {"labels": {"alertname": "PaymentErrorsHigh", "cluster": "demo-cluster", "severity": severity}}
            for severity in ("page", "warning")
        ]})
        replay = self.cli("compare-routing", "grafana-capture.json", "--before", "retire-audit.yml",
                          "--after", "overlap.yml", "--fail-on", "duplicate-match-increase", "--format", "json",
                          "--junit-report", "grafana-rerun.xml", cwd=saved, amtool=str(Path(AMTOOL).resolve()), status=1)
        self.assertEqual(replay, (saved / "grafana-replay.json").read_bytes())
        self.assertEqual((saved / "grafana-rerun.xml").read_bytes(), (saved / "grafana-replay.junit.xml").read_bytes())
        self.assertEqual(json.loads(replay)["summary"]["duplicate_match_increases"], 1)

        prepare = ["prepare-routing-capture", "oncall-delivery.webhook.json", "--keep-label", "alertname",
                   "--keep-label", "severity"]
        prepared = self.cli(*prepare, "--verify-webhook-receiver", "baseline.yml", "--verify-config", "stop.yml",
                            cwd=saved, amtool=str(Path(AMTOOL).resolve()))
        self.assertEqual(prepared, (saved / "delivery-capture.json").read_bytes())
        page = {"labels": {"alertname": "PaymentErrorsHigh", "severity": "page"}}
        self.assertEqual(json.loads(prepared), {"version": "4", "alerts": [page, page]})
        self.cli(*prepare, "--verify-webhook-receiver", "stop.yml", "--output", "unverified.json",
                 cwd=saved, amtool=str(Path(AMTOOL).resolve()), status=1)
        self.assertFalse((saved / "unverified.json").exists())
        replay = self.cli("compare-routing", "delivery-capture.json", "--before", "baseline.yml", "--after", "stop.yml",
                          "--fail-on", "protected-removal", "--protect-receiver", "payments-oncall",
                          "--format", "json", "--junit-report", "delivery-rerun.xml",
                          cwd=saved, amtool=str(Path(AMTOOL).resolve()), status=1)
        self.assertEqual(replay, (saved / "delivery-replay.json").read_bytes())
        xml = (saved / "delivery-replay.junit.xml").read_bytes()
        self.assertEqual((saved / "delivery-rerun.xml").read_bytes(), xml)
        cases = ElementTree.fromstring(xml).findall(".//testcase")
        self.assertEqual(len(cases), 2)
        self.assertTrue(all(case.find("failure") is not None for case in cases))

    def test_bad_invocations_preserve_destination(self):
        old = self.work / "previous run"
        old.mkdir()
        (old / "review.md").write_bytes(b"previous results")
        self.cli("demo", "--routing", "--output-dir", old, status=2, error=b"already exists")
        self.assertEqual([p.name for p in old.iterdir()], ["review.md"])
        self.assertEqual((old / "review.md").read_bytes(), b"previous results")
        for options, error in (([], b"amtool"), (["--candidate-for", "2m"], b"--candidate-for"),
                               (["--sweep"], b"--sweep"), (["--for", "1m"], b"--for"),
                               (["--promtool", "unused"], b"--promtool")):
            with self.subTest(options=options):
                self.cli("demo", "--routing", "--output-dir", "new", *options, status=2, error=error)
                self.assertFalse((self.work / "new").exists())
        self.cli("demo", "--amtool", "unused", status=2, error=b"--routing")

    @unittest.skipUnless(HAS_YAML and os.name == "posix", "needs PyYAML and an executable script")
    def test_completed_comparison_with_unexpected_result_is_a_demo_error(self):
        stub = self.work / "unexpected routing engine"
        stub.write_text(f"#!{sys.executable}\nprint('payments-oncall')\n", encoding="utf-8")
        stub.chmod(0o700)
        self.cli("demo", "--routing", "--amtool", stub, "--output-dir", "review", status=2,
                 error=b"unexpected routing verdict")
        self.assertEqual(list(self.work.iterdir()), [stub])

    @unittest.skipUnless(AMTOOL and HAS_YAML and os.name == "posix", "needs amtool, PyYAML and an executable script")
    def test_engine_error_in_the_second_comparison_leaves_no_partial_export(self):
        wrapper = self.work / "amtool wrapper"
        engine = str(Path(AMTOOL).resolve())
        wrapper.write_text(
            f"#!{sys.executable}\n"
            "import os, sys\n"
            "from pathlib import Path\n"
            "config = next(arg.split('=', 1)[1] for arg in sys.argv if arg.startswith('--config.file='))\n"
            "if 'payments-audit' not in Path(config).read_text():\n"
            "    sys.exit('engine failed on the retirement candidate')\n"
            f"os.execv({engine!r}, [{engine!r}, *sys.argv[1:]])\n", encoding="utf-8")
        wrapper.chmod(0o700)
        self.cli("demo", "--routing", "--amtool", wrapper, "--output-dir", "review", status=2,
                 error=b"engine failed on the retirement candidate")
        self.assertEqual(list(self.work.iterdir()), [wrapper])
