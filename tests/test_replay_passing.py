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
BASE = "baseline.rules.yml"
ALERT = "PaymentQueueBacklog"
OLD, NEW = "flapping.test.yml", "recovery.test.yml"
DEADLINE = ["--timeline-alertname", ALERT, "--timeline-end=6m", "--timeline-resolve-by=4m"]


def manifest(path):
    with ZipFile(path) as archive:
        return json.loads(archive.read("manifest.json"))


@unittest.skipUnless(PROMTOOL, "promtool is required to replay archived candidates")
class ReplayPassingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.original = self.root / "original incident"
        self.fresh = self.root / "new incident"
        self.artifacts = self.root / "reports"
        for directory in (self.original, self.fresh, self.artifacts):
            directory.mkdir()
        for cwd, name, config, matrix in (
            (self.original, OLD, "flapping.incident.json", "flapping.matrix.json"),
            (self.fresh, NEW, "incident.json", "incident.matrix.json"),
        ):
            self.cli(cwd, SAMPLES / config, "--matrix", SAMPLES / matrix, "--output", name)
        self.base_bytes = (SAMPLES / BASE).read_bytes()
        (self.original / BASE).write_bytes(self.base_bytes)
        (self.fresh / BASE).write_bytes(self.held_rule("4m"))
        self.archive = self.root / "selected rules.zip"
        self.next = self.artifacts / "next.zip"
        self.report = self.artifacts / "review.json"
        self.junit = self.artifacts / "review.xml"

    def cli(self, cwd, *args, status=0):
        result = subprocess.run([sys.executable, CLI, *args], cwd=cwd, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, status, result.stderr.decode(errors="replace"))
        return result

    def held_rule(self, duration):
        return self.base_bytes + f"        keep_firing_for: {duration}\n".encode()

    def seed(self, *args, status=0):
        self.cli(self.original, "compare-candidates", OLD, "--before", BASE, *args, "--promtool", PROMTOOL,
                 "--export-passing", self.archive, status=status)

    def replay(self, *options, archive=None, before=BASE, promtool=PROMTOOL, status=0):
        return self.cli(self.fresh, "compare-candidates", NEW, "--before", before,
                        "--from-passing", archive or self.archive, *options, "--promtool", promtool,
                        "--json-report", self.report, "--junit-report", self.junit, status=status)

    def test_selected_v2_candidates_recheck_a_new_incident_in_archive_order_and_record_new_evidence(self):
        fast, spare, slow = "Z 빠른 복구", "unused", "A delayed"
        recording = (b"# shared dependency\r\ngroups:\r\n- name: monitor\r\n  rules:\r\n"
                     b"  - record: queue_ready\r\n    expr: vector(1)\r\n")
        documents = {"monitor.yml": recording, "fast.yml": self.held_rule("1m"), "slow.yml": self.held_rule("4m")}
        for name, data in documents.items():
            (self.original / name).write_bytes(data)
        paths = {fast: ["monitor.yml", "fast.yml"], spare: [BASE], slow: ["slow.yml", "monitor.yml"]}
        options = [arg for name, rules in paths.items() for rule in rules for arg in ("--candidate", name, rule)]
        self.seed(*options, "--gate=regressions", "--include-evidence")
        original_archive = self.archive.read_bytes()
        old_evidence = self.cli(self.original, "export-candidate", self.archive, "--candidate", fast,
                                "--explain", "--format=json").stdout
        shutil.rmtree(self.original)
        before = {p.name: p.read_bytes() for p in self.fresh.iterdir()}
        calls = self.root / "calls"
        recorder = self.root / "recording promtool"
        recorder.write_text(
            f'#!/bin/sh\nprintf "%s %s\\n" "$1" "$2" >> {shlex.quote(str(calls))}\n'
            f'exec {shlex.quote(PROMTOOL)} "$@"\n', encoding="utf-8",
        )
        recorder.chmod(0o755)
        self.replay("--select-candidate", slow, "--select-candidate", fast, *DEADLINE,
                    "--export-passing", self.next, "--include-evidence", promtool=recorder, status=1)
        self.assertEqual(calls.read_text().splitlines(), ["test rules"] * 3)
        self.assertEqual({p.name: p.read_bytes() for p in self.fresh.iterdir()}, before)
        self.assertEqual(self.archive.read_bytes(), original_archive)
        report = json.loads(self.report.read_bytes())
        self.assertEqual(report["candidate_archive"], {
            "path": str(self.archive), "gate": "regressions", "candidate_count": 3,
        })
        self.assertFalse(report["passed"])
        self.assertEqual([(r["name"], r["passed"]) for r in report["candidates"]], [(fast, True), (slow, False)])
        rejected = report["candidates"][1]["comparison"]
        self.assertEqual(rejected["gate"], {"mode": "strict", "passed": False})
        self.assertEqual(rejected["summary"]["still_failing"], 1)
        self.assertEqual(rejected["timeline"]["resolution_gate"]["groups"][0]["status"], "still_firing")
        survivors = manifest(self.next)
        selected, = survivors["candidates"]
        self.assertEqual(selected["name"], fast)
        self.assertEqual(survivors["gate"], "strict")

        for row in report["candidates"]:
            name = row["name"]
            with self.subTest(candidate=name):
                ordered = [documents[path] for path in paths[name]]
                rule_files = [f"rules/{hashlib.sha256(data).hexdigest()}.yml" for data in ordered]
                self.assertEqual(row["rule_files"], rule_files)
                after = []
                for index, data in enumerate(ordered):
                    path = self.root / f"native-{index}.yml"
                    path.write_bytes(data)
                    after.extend(("--after", path))
                direct_json = self.root / f"{name}.json"
                direct = self.cli(self.fresh, "compare", NEW, "--before", BASE, *after, *DEADLINE,
                                  "--promtool", PROMTOOL, "--json-report", direct_json, status=int(not row["passed"]))
                self.assertEqual(row["comparison"], json.loads(direct_json.read_bytes()))
                if row["passed"]:
                    fresh = self.cli(self.fresh, "export-candidate", self.next, "--explain", "--format=json").stdout
                    self.assertEqual(fresh, direct_json.read_bytes())
                    self.assertNotEqual(fresh, old_evidence)
                    shown = self.cli(self.fresh, "export-candidate", self.next, "--explain")
                    self.assertEqual(shown.stdout, direct.stdout)

    @unittest.skipUnless(importlib.util.find_spec("yaml"), "timing sweeps and Kubernetes baselines require PyYAML")
    def test_v1_sweep_rules_with_kubernetes_baseline_preserve_order_and_sweep_metadata(self):
        self.seed("--vary-alert", ALERT, "--keep-firing-for=2m", "--keep-firing-for=1m")
        self.assertEqual(manifest(self.archive)["schema_version"], 1)
        resource = {
            "apiVersion": "monitoring.coreos.com/v1", "kind": "PrometheusRule", "metadata": {"name": "queue"},
            "spec": {"groups": [{"name": "payment-queue", "interval": "1m", "rules": [
                {"alert": ALERT, "expr": 'worker_queue_depth{queue="payments"} > 100', "for": "1m"},
            ]}]},
        }
        baseline = self.fresh / "queue.crd.json"
        baseline.write_text(json.dumps(resource), encoding="utf-8")
        self.replay(*DEADLINE, "--rule-format=kubernetes", "--export-passing", self.next, before=baseline, status=1)
        report = json.loads(self.report.read_bytes())
        sweep = {"alertname": ALERT, "fields": ["keep_firing_for"]}
        self.assertEqual(report["candidate_archive"]["sweep"], sweep)
        self.assertNotIn("sweep", report)
        self.assertEqual([(r["name"], r["passed"]) for r in report["candidates"]], [("2m", False), ("1m", True)])
        offsets = [r["comparison"]["timeline"]["resolution_gate"]["groups"][0] for r in report["candidates"]]
        self.assertEqual([(g["before_resolved_offset_ms"], g["after_resolved_offset_ms"]) for g in offsets],
                         [(180_000, 300_000), (180_000, 240_000)])
        passing = manifest(self.next)
        self.assertEqual(passing["sweep"], sweep)
        self.assertEqual([row["name"] for row in passing["candidates"]], ["1m"])

    def test_zero_new_passers_produce_empty_archive_that_cannot_supply_another_replay(self):
        (self.original / "held.yml").write_bytes(self.held_rule("4m"))
        self.seed("--candidate", "late recovery", "held.yml")
        self.replay(*DEADLINE, "--export-passing", self.next, status=1)
        self.assertFalse(json.loads(self.report.read_bytes())["passed"])
        self.assertEqual(manifest(self.next)["candidates"], [])
        self.report.unlink()
        self.junit.unlink()
        empty = self.root / "empty.zip"
        self.next.rename(empty)
        failed = self.replay("--export-passing", self.next, archive=empty, status=2)
        self.assertEqual(failed.stdout, b"")
        self.assertEqual(list(self.artifacts.iterdir()), [])

    def test_mixed_modes_unknown_or_repeated_selectors_and_output_collision(self):
        self.seed("--candidate", "only", BASE)
        args = ["compare-candidates", NEW, "--before", BASE, "--promtool", PROMTOOL,
                "--json-report", self.report, "--junit-report", self.junit]
        source = ["--from-passing", self.archive]
        prior = self.archive.read_bytes()
        for options in (
            [*source, "--candidate", "local", BASE], [*source, "--vary-alert", ALERT, "--for=1m"],
            [*source, "--keep-firing-for=1m"], ["--candidate", "local", BASE, "--select-candidate", "only"],
            [*source, "--select-candidate", "only", "--select-candidate", "only"],
            [*source, "--select-candidate", "other"], [*source, "--export-passing", self.archive],
        ):
            with self.subTest(options=options):
                rejected = self.cli(self.fresh, *args, *options, status=2)
                self.assertEqual(rejected.stdout, b"")
                self.assertEqual(self.archive.read_bytes(), prior)
                self.assertEqual(list(self.artifacts.iterdir()), [])

    def test_corrupt_rule_bytes_in_selected_candidate_do_not_publish_earlier_results(self):
        altered = self.original / "altered.yml"
        altered.write_bytes(self.held_rule("1m"))
        self.seed("--candidate", "first", BASE, "--candidate", "second", altered.name)
        bad = self.root / "bad.zip"
        member = f"rules/{hashlib.sha256(altered.read_bytes()).hexdigest()}.yml"
        with ZipFile(self.archive) as src, ZipFile(bad, "w") as dest:
            for name in src.namelist():
                dest.writestr(name, src.read(name) + (b"# changed\n" if name == member else b""))
        rejected = self.replay("--export-passing", self.next, "--include-evidence", archive=bad, status=2)
        self.assertEqual(rejected.stdout, b"")
        self.assertEqual(list(self.artifacts.iterdir()), [])

    def test_new_archive_created_by_another_writer_during_replay_preserves_it_and_rolls_back_reports(self):
        self.seed("--candidate", "queue", BASE)
        original = self.archive.read_bytes()
        proxy = self.root / "promtool during concurrent export"
        proxy.write_text(
            f'#!/bin/sh\n(set -C; printf "other review" > {shlex.quote(str(self.next))}) 2>/dev/null || true\n'
            f'exec {shlex.quote(PROMTOOL)} "$@"\n', encoding="utf-8",
        )
        proxy.chmod(0o755)
        failed = self.replay("--export-passing", self.next, promtool=proxy, status=2)
        self.assertEqual(failed.stdout, b"")
        self.assertEqual({p.name: p.read_bytes() for p in self.artifacts.iterdir()}, {self.next.name: b"other review"})
        self.assertEqual(self.archive.read_bytes(), original)
