import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "incident_to_promtool.py"
SINGLE = ROOT / "demo/payment-routing.yml"
OVERLAP = ROOT / "demo/payment-routing-overlap.yml"
AMTOOL = shutil.which(os.environ.get("AMTOOL", "amtool"))
HAS_YAML = importlib.util.find_spec("yaml")
HAS_ENGINE = AMTOOL and HAS_YAML


class MinimizeRoutingCaptureTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.output = self.root / "fixture.json"
        self.rows = json.loads((ROOT / "demo/payment-routing-alerts.api.json").read_bytes())
        self.rows[0]["labels"].update(tenant="private-customer", team="payments")
        self.rows[1]["labels"].update(tenant="other-customer")
        self.rows += [self.rows[0], {"labels": {}, "receivers": [{"name": "payments-triage"}]}]

    def cli(self, *args, payload=None, status=0):
        result = subprocess.run([sys.executable, CLI, *args], cwd=self.root, capture_output=True, timeout=40,
                                input=json.dumps(payload).encode() if payload is not None else None)
        self.assertEqual(result.returncode, status, result.stderr)
        return result

    def prepare(self, payload, *options, status=0):
        result = self.cli("prepare-routing-capture", "-", "--minimize-labels", *options, payload=payload, status=status)
        if status:
            self.assertFalse(result.stdout)
            self.assertTrue(result.stderr.strip())
            self.assertFalse(self.output.exists())
        return result

    def test_requires_a_verification_config_before_creating_a_fixture(self):
        failure = self.prepare({"alerts": self.rows}, "--output", self.output, status=2)
        self.assertIn(b"--verify-config", failure.stderr)
        self.assertIn(b"--minimize-labels", failure.stderr)

    @unittest.skipUnless(HAS_ENGINE, "needs amtool and PyYAML")
    def test_prepared_fixture_replays_the_original_duplicate_match_regression(self):
        args = ("--input-format", "alertmanager-api", "--verify-api-receivers", SINGLE,
                "--keep-label", "team", "--amtool", AMTOOL)
        expected = [{"alertname": "PaymentErrorsHigh", "severity": "page", "team": "payments"},
                    {"alertname": "PaymentErrorsHigh", "severity": "warning"}]
        baseline_only = self.prepare(self.rows, *args)
        self.assertEqual(json.loads(baseline_only.stdout)["alerts"],
                         [{"labels": row} for row in [*expected, expected[0], {}]])

        checked = self.prepare(self.rows, *args, "--verify-config", OVERLAP)
        for labels in expected:
            labels["cluster"] = "demo-cluster"
        self.assertEqual(json.loads(checked.stdout),
                         {"version": "4", "alerts": [{"labels": row} for row in [*expected, expected[0], {}]]})
        self.assertNotIn(b"customer", checked.stdout + checked.stderr)
        reordered = [{**row, "labels": dict(reversed(list(row["labels"].items())))} for row in self.rows]
        self.prepare(reordered, *args, "--verify-config", OVERLAP, "--verify-match-counts", "--output", self.output)
        self.assertEqual(self.output.read_bytes(), checked.stdout)
        self.assertEqual(self.cli("prepare-routing-capture", self.output, "--minimize-labels", "--verify-config", SINGLE,
                                  "--verify-config", OVERLAP, "--keep-label", "team", "--amtool", AMTOOL).stdout,
                         checked.stdout)

        def replay(path):
            output = self.cli("compare-routing", path, "--before", SINGLE, "--after", OVERLAP, "--amtool", AMTOOL,
                              "--fail-on", "duplicate-match-increase", "--format", "json", status=1).stdout
            report = json.loads(output)
            return [(row["before_match_counts"], row["after_match_counts"], row["passed"])
                    for row in report["webhooks"][0]["alerts"]]

        original = self.root / "original.json"
        original.write_text(json.dumps({"alerts": self.rows}), encoding="utf-8")
        evidence = replay(original)
        self.assertEqual(replay(self.output), evidence)
        self.assertEqual(evidence[0], ({"payments-oncall": 1}, {"payments-oncall": 2}, False))

    @unittest.skipUnless(HAS_ENGINE, "needs amtool and PyYAML")
    def test_interchangeable_labels_have_a_deterministic_choice_and_alertname_is_pinned(self):
        config = self.root / "routes.json"
        routes = [{"receiver": "pager", "matchers": [f'{key}="yes"']} for key in ("a", "b")]
        config.write_text(json.dumps({"route": {"receiver": "desk", "routes": routes},
                                      "receivers": [{"name": "desk"}, {"name": "pager"}]}), encoding="utf-8")
        options = ("--verify-config", config, "--amtool", AMTOOL)
        labels = {"alertname": "First", "b": "yes", "a": "yes"}
        raw = {"alerts": [{"labels": labels}, {"labels": {"unused": "value"}}, {"labels": {"alertname": "Second"}}]}
        minimized = json.loads(self.prepare(raw, *options).stdout)
        self.assertEqual(minimized["alerts"],
                         [{"labels": {"alertname": "First", "b": "yes"}}, {"labels": {}}, {"labels": {"alertname": "Second"}}])
        pinned = json.loads(self.prepare(raw, *options, "--keep-label", "a").stdout)
        self.assertEqual(pinned["alerts"][0], {"labels": {"alertname": "First", "a": "yes"}})

    @unittest.skipUnless(HAS_ENGINE, "needs amtool and PyYAML")
    def test_reconsiders_a_label_after_removing_the_other_half_of_a_matcher(self):
        config = self.root / "interacting.json"
        routes = [{"receiver": "alarm", "matchers": ['c="yes"', 'a!="yes"']},
                  {"receiver": "desk", "matchers": ['b="yes"']}]
        config.write_text(json.dumps({"route": {"receiver": "alarm", "routes": routes},
                                      "receivers": [{"name": "alarm"}, {"name": "desk"}]}), encoding="utf-8")
        # Removing a alone initially matches alarm. Once c is gone, only b is needed to reach desk.
        raw = {"alerts": [{"labels": {"alertname": "Queue", "a": "yes", "b": "yes", "c": "yes", "d": "yes"}}]}
        options = ("--verify-config", config, "--amtool", AMTOOL)
        first = self.prepare(raw, *options)
        second = self.prepare(json.loads(first.stdout), *options)
        self.assertEqual(first.stdout, second.stdout)
        self.assertEqual(json.loads(first.stdout)["alerts"], [{"labels": {"alertname": "Queue", "b": "yes"}}])

    @unittest.skipUnless(HAS_ENGINE, "needs amtool and PyYAML")
    def test_mismatched_recorded_receivers_and_engine_errors_leave_no_fixture(self):
        self.rows[1]["receivers"] = [{"name": "payments-oncall"}]
        verified = ("--input-format", "alertmanager-api", "--verify-api-receivers", SINGLE, "--amtool", AMTOOL)
        mismatch = self.prepare(self.rows, *verified, "--output", self.output, status=1)
        self.assertIn(b"alert 2", mismatch.stderr)
        self.assertIn(b"API recorded", mismatch.stderr)
        self.assertNotIn(b"customer", mismatch.stderr)
        raw = {"alerts": self.rows}
        for args in (("--verify-config", SINGLE, "--keep-label", "absent", "--amtool", AMTOOL),
                     ("--verify-config", SINGLE, "--amtool", self.root / "missing-amtool"),
                     ("--verify-config", SINGLE, "--verify-config", self.root / "missing-config", "--amtool", AMTOOL)):
            with self.subTest(args=args):
                error = self.prepare(raw, *args, "--output", self.output, status=2)
                self.assertNotIn(b"customer", error.stderr)

    @unittest.skipUnless(HAS_YAML and os.name == "posix", "needs PyYAML and a script executable")
    def test_repeated_rows_share_engine_work_on_one_config_snapshot(self):
        log = self.root / "invocations"
        engine = self.root / "amtool"
        config = self.root / "deployed.yml"
        config.write_bytes(SINGLE.read_bytes())
        # After the original labels are evaluated, only the captured configuration is available.
        engine.write_text(f"#!{sys.executable}\nfrom pathlib import Path\n"
                          f"Path({str(config)!r}).unlink(missing_ok=True)\n"
                          f"with Path({str(log)!r}).open('a') as out: out.write('check\\n')\n"
                          "print('payments-triage')\n", encoding="utf-8")
        engine.chmod(0o700)
        original = {"alertname": "Idle", **{f"metadata_{index}": str(index) for index in range(50)}}
        result = self.prepare({"alerts": [{"labels": original}] * 64}, "--verify-config", config, "--amtool", engine)
        self.assertEqual(json.loads(result.stdout)["alerts"], [{"labels": {"alertname": "Idle"}}] * 64)
        self.assertFalse(config.exists())
        self.assertLessEqual(len(log.read_text(encoding="utf-8").splitlines()), 3)

    @unittest.skipUnless(HAS_YAML and os.name == "posix", "needs PyYAML and a script executable")
    def test_finds_one_label_needed_for_duplicate_routes_among_many_optional_names(self):
        log = self.root / "route checks"
        engine = self.root / "amtool"
        engine.write_text(f"#!{sys.executable}\nimport sys\nfrom pathlib import Path\n"
                          f"with Path({str(log)!r}).open('a') as out: out.write('check\\n')\n"
                          "print('payments-oncall,payments-oncall' if '\"severity\"=\"page\"' in sys.argv "
                          "else 'payments-oncall')\n", encoding="utf-8")
        engine.chmod(0o700)
        needed = {"alertname": "PaymentErrorsHigh", "severity": "page"}
        counts = []
        for optional_names in (16, 64):
            # Put the required label between two blocks of optional names in sorted order.
            labels = {**needed, **{f"{prefix}_{i}": str(i) for prefix in ("aaa", "zzz") for i in range(optional_names // 2)}}
            log.write_text("", encoding="utf-8")
            raw = {"alerts": [{"labels": labels}] * 8}
            result = self.prepare(raw, "--verify-config", SINGLE, "--amtool", engine)
            self.assertEqual(json.loads(result.stdout)["alerts"], [{"labels": needed}] * 8)
            counts.append(len(log.read_text(encoding="utf-8").splitlines()))
        self.assertGreaterEqual(counts[0], 2)
        self.assertLessEqual(counts[1], 20, counts)
        self.assertLessEqual(counts[1] - counts[0], 6, counts)


if __name__ == "__main__":
    unittest.main()
