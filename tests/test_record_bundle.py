import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demo" / "record"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))


@unittest.skipUnless(PROMTOOL, "needs promtool")
class RecordBundleTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.archive = self.root / "saved incident.zip"

    def cli(self, *args, cwd=None, stdin=b"", status=0, zone="UTC"):
        result = subprocess.run(
            [sys.executable, "-E", "-S", ROOT / "incident_to_promtool.py", *args],
            cwd=cwd or self.root, input=stdin, env=dict(os.environ, TZ=zone), capture_output=True, timeout=30,
        )
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        self.assertNotIn(b"Traceback", result.stderr)
        return result.stdout

    def regenerate(self, archive, summary):
        folder = self.root / "offline replay"
        with ZipFile(archive) as bundle:
            self.assertEqual(json.loads(bundle.read("capture.json")), summary)
            bundle.extractall(folder)
        self.cli("incident.json", "--matrix", "incident.matrix.json", "--output", "regenerated.test.yml",
                 *summary["generation_options"], cwd=folder)
        fixture = folder / "incident.test.yml"
        self.assertEqual(fixture.read_bytes(), (folder / "regenerated.test.yml").read_bytes())
        self.assertEqual(summary["fixture_sha256"], hashlib.sha256(fixture.read_bytes()).hexdigest())
        native = subprocess.run([PROMTOOL, "test", "rules", fixture], cwd=self.root, capture_output=True, timeout=30)
        self.assertEqual(native.returncode, 0, native.stdout + native.stderr)

    def test_stdin_bundle_is_reproducible_and_compares_without_original_rule_paths(self):
        rules = [
            (DEMO / "before.rules.yml").read_bytes(),
            b"groups:\n- name: auxiliary\n  rules:\n  - record: queue:total\n    expr: sum(queue)\n",
        ]
        matrix = (DEMO / "incident.matrix.json").read_bytes()
        other = self.root / "second.zip"
        for archive, zone in ((self.archive, "UTC+8"), (other, "UTC-8")):
            with TemporaryDirectory(prefix="private-origin-") as temp:
                flags = []
                for i, content in enumerate(rules):
                    path = Path(temp) / str(i) / "private-[name].yml"
                    path.parent.mkdir()
                    path.write_bytes(content)
                    flags.extend(("--rule-file", path))
                output = self.cli("record", "--matrix", "-", *flags, "--alertname", "QueueBacklog",
                                  "--promtool", PROMTOOL, "--summary-format", "json", "--bundle", archive,
                                  cwd=temp, stdin=matrix, zone=zone)
        self.assertEqual(self.archive.read_bytes(), other.read_bytes())
        moved = self.archive.rename(self.root / "renamed.zip")
        summary = json.loads(output)
        self.assertEqual(summary["fixture_path"], "incident.test.yml")
        self.assertEqual(summary["checkpoint_count"], 6)
        names = ["rules/rules-1.yml", "rules/rules-2.yml"]
        self.assertEqual(summary["recording"]["rule_files"], [
            {"path": name, "sha256": hashlib.sha256(data).hexdigest()} for name, data in zip(names, rules)
        ])
        with ZipFile(moved) as bundle:
            self.assertEqual([bundle.read(name) for name in names], rules)
            self.assertEqual(json.loads(bundle.read("incident.test.yml"))["rule_files"], names)
            for name in bundle.namelist():
                self.assertNotIn(b"private-", bundle.read(name))
        self.cli("verify-bundle", moved, "--require-metric", "queue", "--max-gap", "1m")
        self.cli("compare-bundle", moved, "--after", DEMO / "after.rules.yml", "--promtool", PROMTOOL,
                 "--json-report", "review.json", status=1)
        report = json.loads((self.root / "review.json").read_bytes())
        self.assertEqual(report["summary"]["before"], {"matched": 6, "total": 6})
        self.assertEqual(report["summary"]["after"], {"matched": 4, "total": 6})
        self.assertEqual([row["offset_ms"] for row in report["fixtures"][0]["changes"]], [120_000, 180_000])
        self.regenerate(moved, summary)

    def test_refreshing_the_manifest_does_not_change_the_recorded_rule_identity(self):
        self.cli("record", "--matrix", DEMO / "incident.matrix.json", "--rule-file", DEMO / "before.rules.yml",
                 "--alertname", "QueueBacklog", "--promtool", PROMTOOL, "--bundle", self.archive)
        with ZipFile(self.archive) as bundle:
            original = {name: bundle.read(name) for name in bundle.namelist()}

        for change in ("rules/rules-1.yml", "incident.test.yml"):
            with self.subTest(change=change):
                files = original.copy()
                if change == "incident.test.yml":
                    test = json.loads(files[change])
                    test["rule_files"] = ["rules/rules-2.yml"]
                    files[change] = json.dumps(test).encode()
                    summary = json.loads(files["capture.json"])
                    summary["fixture_sha256"] = hashlib.sha256(files[change]).hexdigest()
                    files["capture.json"] = json.dumps(summary).encode()
                else:
                    # Even a semantically equivalent rule has a different identity.
                    files[change] += b"\n"
                manifest = json.loads(files.pop("manifest.json"))
                manifest["files"] = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
                with ZipFile(self.archive, "w") as bundle:
                    for name, data in files.items():
                        bundle.writestr(name, data)
                    bundle.writestr("manifest.json", json.dumps(manifest))
                result = self.cli("verify-bundle", self.archive, "--replay", "--promtool", PROMTOOL,
                                  "--batch", "--format", "json", status=2)
                self.assertIn("recorded rule", json.loads(result)["bundles"][0]["error"])

    def test_configured_bundle_keeps_raw_samples_and_supplied_checks_for_regeneration(self):
        matrix = json.loads((DEMO / "incident.matrix.json").read_bytes())
        matrix["data"]["result"][0]["values"][1][0] = 1735689659.999
        (self.root / "matrix.json").write_text(json.dumps(matrix), encoding="utf-8")
        summary = json.loads(self.cli(
            "record", ROOT / "demo/churn/demo.json", "--matrix", "matrix.json",
            "--rule-file", DEMO / "before.rules.yml", "--alertname", "QueueBacklog",
            "--round-up", "--require-metric", "queue", "--max-gap", "61s",
            "--promtool", PROMTOOL, "--bundle", self.archive, "--summary-format", "json",
        ))
        self.assertEqual(summary["recording"]["supplied_checkpoints"], 4)
        self.assertEqual(summary["recording"]["added_checkpoints"], 2)
        self.assertEqual(summary["shifted_sample_count"], 1)
        self.assertIn("--round-up", summary["generation_options"])
        with ZipFile(self.archive) as bundle:
            self.assertEqual(json.loads(bundle.read("incident.matrix.json")), matrix)
            config = json.loads(bundle.read("incident.json"))
            self.assertNotIn("selectors", config)
            self.assertEqual(len(config["expectations"]), 6)
            self.assertEqual(json.loads(bundle.read("coverage.json"))["gate"], summary["coverage_gate"])
        self.regenerate(self.archive, summary)

    def test_failures_never_publish_a_partial_bundle_or_replace_an_existing_one(self):
        args = ["record", "--matrix", DEMO / "incident.matrix.json", "--rule-file", DEMO / "before.rules.yml",
                "--alertname", "QueueBacklog", "--promtool", PROMTOOL, "--bundle", self.archive]
        self.cli(*args, "--output", "ignored.yml", status=2)
        self.cli(*args, "--max-gap", "59s", status=1)
        config = json.loads((DEMO / "record.json").read_bytes())
        config["expectations"] = [{"at": "1m", "alertname": "QueueBacklog", "alerts": []}]
        (self.root / "wrong.json").write_text(json.dumps(config), encoding="utf-8")
        self.assertEqual(self.cli(*args, "wrong.json", "--summary-format", "json", status=1), b"")
        self.assertEqual(list(self.root.iterdir()), [self.root / "wrong.json"])
        self.archive.write_bytes(b"existing archive")
        self.cli(*args, status=1)
        self.assertEqual(self.archive.read_bytes(), b"existing archive")
