import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demo"
CLI = ROOT / "incident_to_promtool.py"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))
CONTEXT = {"external_labels": {"cluster": "prod-east", "team.name": "결제"}, "external_url": "https://prom.example.invalid/east"}


class ExternalTemplateContextTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.incident = json.loads((DEMO / "demo.json").read_bytes())
        self.config = self.root / "source.json"
        self.rules = self.root / self.incident["rule_files"][0]
        self.rules.write_text("""groups:
  - name: payment
    interval: 30s
    rules:
      - alert: PaymentErrorsHigh
        expr: sum(rate(payment_http_requests_total{code="500"}[2m])) > 1
        for: 2m
        labels:
          routed_cluster: '{{ $externalLabels.cluster }}'
        annotations:
          summary: '{{ index $externalLabels "team.name" }} at {{ $externalURL }}'
""", encoding="utf-8")
        self.expected = {"labels": {"routed_cluster": "prod-east"},
                         "annotations": {"summary": "결제 at https://prom.example.invalid/east"}}
        self.incident["expectations"][1]["alerts"] = [self.expected]

    def cli(self, *args, cwd=None, status=0):
        result = subprocess.run([sys.executable, CLI, *args], cwd=cwd or self.root, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        return result

    def generate(self, filename, context):
        self.config.write_text(json.dumps({**self.incident, **context}), encoding="utf-8")
        self.cli(self.config, "--matrix", DEMO / "incident.matrix.json", "--output", filename)
        return self.root / filename

    def replay(self, fixture, status=0):
        result = subprocess.run([PROMTOOL, "test", "rules", fixture.name], cwd=fixture.parent,
                                capture_output=True, timeout=30)
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        return result

    @unittest.skipUnless(PROMTOOL, "requires promtool")
    def test_manual_template_expectation_depends_on_exact_deployment_context(self):
        fixture = self.generate("manual.test.yml", CONTEXT)
        group, = json.loads(fixture.read_bytes())["tests"]
        for key in CONTEXT:
            self.assertEqual(group[key], CONTEXT[key])
        # External labels become alert labels only when the rule copies them explicitly.
        expected, = group["alert_rule_test"][1]["exp_alerts"]
        self.assertEqual(expected, {"exp_labels": self.expected["labels"], "exp_annotations": self.expected["annotations"]})
        self.replay(fixture)
        for name, context in (("absent", {}), ("other", {**CONTEXT, "external_url": "https://prom.example.invalid/west"})):
            with self.subTest(name=name):
                mismatch = self.replay(self.generate(f"{name}.test.yml", context), status=1)
                self.assertIn(b"PaymentErrorsHigh", mismatch.stdout + mismatch.stderr)

    @unittest.skipUnless(PROMTOOL, "requires promtool")
    def test_webhook_expectations_and_relocated_bundle_replay_the_same_templates(self):
        hook = {"version": "4", "externalURL": "https://alertmanager.example.invalid", "alerts": [{
            "status": "firing", "labels": {"alertname": "PaymentErrorsHigh", "cluster": "prod-east", **self.expected["labels"]},
            "annotations": self.expected["annotations"],
        }]}
        source = self.root / "notification.json"
        source.write_text(json.dumps(hook), encoding="utf-8")
        self.incident["expectations"][1] = {"at": "7m", "alertname": "PaymentErrorsHigh",
                                           "alertmanager_webhook": source.name, "drop_labels": ["cluster"]}
        self.replay(self.generate("webhook.test.yml", CONTEXT))
        archive = self.root / "incident.zip"
        self.cli("bundle", self.config, "--matrix", DEMO / "incident.matrix.json", "--output", archive)
        source.unlink()
        self.config.unlink()
        self.rules.unlink()
        verified = json.loads(self.cli("verify-bundle", archive, "--format", "json").stdout)
        self.assertIn("incident.json", verified["verified_files"])
        detached = self.root / "detached"
        with ZipFile(archive) as bundle:
            bundle.extractall(detached)
        portable = json.loads((detached / "incident.json").read_bytes())
        for key in CONTEXT:
            self.assertEqual(portable[key], CONTEXT[key])
        self.assertEqual(portable["expectations"][1]["alerts"], [self.expected])
        copy = detached / "regenerated.yml"
        self.cli("incident.json", "--matrix", "incident.matrix.json", "--output", copy.name, cwd=detached)
        self.assertEqual(copy.read_bytes(), (detached / "incident.test.yml").read_bytes())
        self.replay(copy)
        report = detached / "comparison.json"
        self.cli("compare-bundle", archive, "--after", detached / portable["rule_files"][0],
                 "--promtool", PROMTOOL, "--json-report", report)
        self.assertTrue(json.loads(report.read_bytes())["gate"]["passed"])

    def test_omission_and_explicit_empty_values_round_trip_independently(self):
        for index, context in enumerate(({}, {"external_url": ""}, {"external_labels": {}},
                                         {"external_url": "", "external_labels": {}},
                                         {"external_url": "https://example.invalid/경로/?q=%2F#x"})):
            with self.subTest(context=context):
                group, = json.loads(self.generate(f"fixture-{index}.yml", context).read_bytes())["tests"]
                self.assertEqual({key: group[key] for key in CONTEXT if key in group}, context)
                if not context:
                    self.assertEqual(set(group), {"interval", "start_timestamp", "input_series", "alert_rule_test"})
                archive = self.root / f"source-{index}.zip"
                self.cli("bundle", self.config, "--matrix", DEMO / "incident.matrix.json", "--output", archive)
                with ZipFile(archive) as bundle:
                    bundled = json.loads(bundle.read("incident.json"))
                    self.assertEqual({key: bundled[key] for key in CONTEXT if key in bundled}, context)

    def test_invalid_context_is_reported_before_reading_samples_or_creating_outputs(self):
        cases = {"external_labels": [None, [], {"": "value"}, {"team": 3}, {"team": None},
                                     {"bad\ud800": "value"}, {"team": "\udfff"}],
                 "external_url": [None, 42, {}, "\ud800"]}
        for field, invalid in cases.items():
            for value in invalid:
                with self.subTest(field=field, value=repr(value)):
                    self.config.write_text(json.dumps({**self.incident, field: value}), encoding="utf-8")
                    for prefix, filename in (([], "fixture.yml"), (["bundle"], "capture.zip")):
                        output = self.root / filename
                        error = self.cli(*prefix, self.config, "--matrix", "missing-samples.json", "--output", output, status=1)
                        self.assertIn(field.encode(), error.stderr)
                        self.assertNotIn(b"missing-samples", error.stderr)
                        self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
