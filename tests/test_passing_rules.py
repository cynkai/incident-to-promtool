import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "incident_to_promtool.py"
SAMPLES = ROOT / "demo" / "recovery"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))
HAS_YAML = importlib.util.find_spec("yaml") is not None
FIXTURE, BASELINE, ALERT = "queue.test.yml", "baseline.rules.yml", "PaymentQueueBacklog"
TIMING = ["--timeline-alertname", ALERT, "--timeline-end=12m", "--timeline-fire-by=2m",
          "--timeline-resolve-by=8m", "--timeline-max-refires=0"]


@unittest.skipUnless(PROMTOOL, "promtool is required for candidate rule exports")
class PassingRulesTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "inputs"
        self.source.mkdir()
        self.out = self.root / "artifacts"
        self.out.mkdir()
        self.archive = self.out / "passing rules.zip"
        self.report, self.junit = self.out / "review.json", self.out / "review.xml"
        self.exported = self.root / "chosen rules"
        shutil.copyfile(SAMPLES / BASELINE, self.source / BASELINE)
        document = json.loads((SAMPLES / "flapping.incident.json").read_bytes())
        document["expectations"].append({"at": "1m", "alertname": ALERT, "alerts": []})
        (self.source / "incident.json").write_text(json.dumps(document), encoding="utf-8")
        self.cli("incident.json", "--matrix", SAMPLES / "flapping.matrix.json", "--output", FIXTURE)

    def cli(self, *args, status=0):
        result = subprocess.run([sys.executable, CLI, *args], cwd=self.source, capture_output=True,
                                text=True, timeout=30)
        self.assertEqual(result.returncode, status, result.stderr + result.stdout)
        return result.stdout

    def compare_candidates(self, *options, before=BASELINE, status=0, archive=True):
        extra = ["--export-passing", self.archive] if archive else []
        return self.cli("compare-candidates", FIXTURE, "--before", before, *options, "--promtool", PROMTOOL, *extra,
                        "--json-report", self.report, "--junit-report", self.junit, status=status)

    def assert_native_replay(self, row, filenames, *options):
        output = self.root / "replay.json"
        after = [arg for name in filenames for arg in ("--after", self.exported / name)]
        self.cli("compare", FIXTURE, "--before", BASELINE, *after, *options, "--promtool", PROMTOOL,
                 "--json-report", output)
        self.assertEqual(json.loads(output.read_bytes()), row["comparison"])

    def test_named_exports_deduplicate_payloads_and_restore_each_ruleset_in_order(self):
        shared = "recording.yml"
        (self.source / shared).write_bytes(b"# preserve raw bytes\r\ngroups:\r\n- name: aux\r\n  rules:\r\n"
                                           b"  - record: queue_constant\r\n    expr: vector(1)\r\n")
        silent = "never-fires.yml"
        (self.source / silent).write_bytes((self.source / BASELINE).read_bytes().replace(b"> 100", b"> 10000"))
        first, second = "West / canary", "East"
        options = ["--candidate", first, shared, "--candidate", "silent", silent, "--candidate", first, BASELINE,
                   "--candidate", second, BASELINE, "--candidate", second, shared]
        without = self.compare_candidates(*options, status=1, archive=False)
        json_before, junit_before = self.report.read_bytes(), self.junit.read_bytes()
        self.report.unlink()
        self.junit.unlink()
        with_export = self.compare_candidates(*options, status=1)
        self.assertEqual(with_export, without)
        self.assertEqual((self.report.read_bytes(), self.junit.read_bytes()), (json_before, junit_before))

        documents = [(self.source / name).read_bytes() for name in (shared, BASELINE)]
        hashes = [hashlib.sha256(data).hexdigest() for data in documents]
        with ZipFile(self.archive) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual(manifest["kind"], "incident-to-promtool/passing-rules")
            self.assertEqual((manifest["schema_version"], manifest["gate"]), (1, "strict"))
            self.assertEqual([(row["name"], row["rules"]) for row in manifest["candidates"]],
                             [(first, hashes), (second, hashes[::-1])])
            self.assertCountEqual(archive.namelist(), ["manifest.json", *(f"rules/{value}.yml" for value in hashes)])
            for value, data in zip(hashes, documents):
                self.assertEqual(archive.read(f"rules/{value}.yml"), data)
        listing = self.cli("export-candidate", self.archive, "--list")
        self.assertIn(first, listing)
        self.assertIn(second, listing)
        self.assertLess(listing.index(first), listing.index(second))
        self.assertNotIn("silent", listing)
        self.cli("export-candidate", self.archive, "--output-dir", self.exported, status=2)
        self.cli("export-candidate", self.archive, "--candidate", "silent", "--output-dir", self.exported, status=2)
        self.assertFalse(self.exported.exists())

        self.cli("export-candidate", self.archive, "--candidate", second, "--output-dir", self.exported)
        names = ["rules-1.yml", "rules-2.yml"]
        self.assertCountEqual([path.name for path in self.exported.iterdir()], names)
        self.assertEqual([(self.exported / name).read_bytes() for name in names], documents[::-1])
        row = next(row for row in json.loads(json_before)["candidates"] if row["name"] == second)
        self.assert_native_replay(row, names)

    @unittest.skipUnless(HAS_YAML, "timing grids require PyYAML")
    def test_single_passing_grid_pair_exports_by_default_and_replays_both_settings(self):
        self.compare_candidates("--vary-alert", ALERT, "--for", "0s", "--for", "1m",
                                "--keep-firing-for", "0s", "--keep-firing-for", "1m", *TIMING, status=1)
        report = json.loads(self.report.read_bytes())
        row, = [entry for entry in report["candidates"] if entry["passed"]]
        with ZipFile(self.archive) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual(manifest["sweep"], {"alertname": ALERT, "fields": ["for", "keep_firing_for"]})
            candidate, = manifest["candidates"]
            self.assertEqual(candidate["name"], "for=1m, keep_firing_for=1m")
        self.cli("export-candidate", self.archive, "--output-dir", self.exported)
        self.assert_native_replay(row, ["rules-1.yml"], *TIMING)

    def test_no_passing_candidates_produce_a_listable_empty_archive(self):
        self.compare_candidates("--candidate", "flapping", BASELINE, *TIMING, status=1)
        with ZipFile(self.archive) as archive:
            self.assertEqual(archive.namelist(), ["manifest.json"])
            self.assertEqual(json.loads(archive.read("manifest.json"))["candidates"], [])
        self.assertIn("pass", self.cli("export-candidate", self.archive, "--list").lower())
        self.cli("export-candidate", self.archive, "--output-dir", self.exported, status=2)
        self.assertFalse(self.exported.exists())

    def test_regressions_export_uses_evaluated_rule_bytes_after_the_source_changes(self):
        original = (self.source / BASELINE).read_bytes().replace(b"> 100", b"> 10000")
        before, proposed = self.source / "silent baseline.yml", self.source / "silent candidate.yml"
        before.write_bytes(original)
        proposed.write_bytes(original)
        proxy = self.root / "promtool"
        marker = shlex.quote(str(self.root / "baseline-evaluated"))
        proxy.write_text(
            '#!/bin/sh\nif [ "$1 $2" = "test rules" ]; then\n'
            f'  if [ -f {marker} ]; then printf "groups: []\\n" > {shlex.quote(str(proposed))}; fi\n'
            f'  touch {marker}\nfi\n'
            f'exec {shlex.quote(PROMTOOL)} "$@"\n', encoding="utf-8",
        )
        proxy.chmod(0o755)
        self.cli("compare-candidates", FIXTURE, "--before", before.name, "--candidate", "unchanged", proposed.name,
                 "--gate=regressions", "--promtool", proxy, "--export-passing", self.archive,
                 "--json-report", self.report)
        self.assertNotEqual(proposed.read_bytes(), original)
        row, = json.loads(self.report.read_bytes())["candidates"]
        self.assertTrue(row["passed"])
        self.assertGreater(row["comparison"]["summary"]["still_failing"], 0)
        with ZipFile(self.archive) as archive:
            self.assertEqual(json.loads(archive.read("manifest.json"))["gate"], "regressions")
        self.cli("export-candidate", self.archive, "--output-dir", self.exported)
        self.assertEqual((self.exported / "rules-1.yml").read_bytes(), original)

    @unittest.skipUnless(HAS_YAML, "PrometheusRule conversion requires PyYAML")
    def test_kubernetes_candidate_exports_native_rules_from_an_all_passing_run(self):
        resource = {
            "apiVersion": "monitoring.coreos.com/v1", "kind": "PrometheusRule", "metadata": {"name": "queue"},
            "spec": {"groups": [{"name": "payment-queue", "interval": "1m", "rules": [
                {"alert": ALERT, "expr": 'worker_queue_depth{queue="payments"} > 100', "for": "1m"},
            ]}]},
        }
        baseline, candidate = "original.crd.json", "proposed.crd.json"
        (self.source / baseline).write_text(json.dumps(resource), encoding="utf-8")
        resource["spec"]["groups"][0]["rules"][0]["keep_firing_for"] = "1m"
        (self.source / candidate).write_text(json.dumps(resource), encoding="utf-8")
        self.compare_candidates("--candidate", "rollout", candidate, "--rule-format", "kubernetes",
                                *TIMING, before=baseline)
        self.cli("export-candidate", self.archive, "--output-dir", self.exported)
        native = self.exported / "rules-1.yml"
        subprocess.run([PROMTOOL, "check", "rules", native], capture_output=True, check=True, timeout=30)
        row, = json.loads(self.report.read_bytes())["candidates"]
        self.assert_native_replay(row, [native.name], *TIMING)

    def test_native_error_in_later_candidate_publishes_no_outputs(self):
        broken = self.source / "broken.yml"
        broken.write_text("groups: [\n", encoding="utf-8")
        stdout = self.compare_candidates("--candidate", "good", BASELINE, "--candidate", "broken", broken, status=2)
        self.assertEqual(stdout, "")
        self.assertEqual(list(self.out.iterdir()), [])

    def test_existing_archive_and_shared_output_paths_are_rejected(self):
        self.archive.write_bytes(b"prior archive")
        self.compare_candidates("--candidate", "good", BASELINE, status=2)
        self.assertEqual({path: path.read_bytes() for path in self.out.iterdir()}, {self.archive: b"prior archive"})
        self.archive.unlink()
        for path in (self.report, self.junit):
            with self.subTest(destination=path):
                self.cli("compare-candidates", FIXTURE, "--before", BASELINE, "--candidate", "good", BASELINE,
                         "--json-report", self.report, "--junit-report", self.junit, "--export-passing", path,
                         "--promtool", PROMTOOL, status=2)
                self.assertEqual(list(self.out.iterdir()), [])
