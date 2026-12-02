import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile


CLI = Path(__file__).resolve().parents[1] / "incident_to_promtool.py"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))
START = 1_735_689_600
COUNTS = {"NaN": 1, "+Inf": 2, "-Inf": 1}


def matrix(*series):
    return {"status": "success", "data": {"resultType": "matrix", "result": list(series)}}


def samples(name, values):
    return {"metric": {"__name__": name}, "values": [[START + 60 * i, value] for i, value in enumerate(values)]}


class NonfiniteCaptureTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.config = self.root / "capture.json"
        self.raw = self.root / "source.matrix.json"
        self.overlap = self.root / "overlap.matrix.json"
        self.fixture = self.root / "samples.test.yml"
        expressions = {"NotNumber": "ratio != ratio", "Above": "ratio > 1e100", "Below": "ratio < -1e100"}
        rules = [{"alert": name, "expr": expr} for name, expr in expressions.items()]
        (self.root / "rules.yml").write_text(json.dumps({"groups": [{"name": "samples", "interval": "1m", "rules": rules}]}))
        self.spec = {"start": "2025-01-01T00:00:00Z", "end": "2025-01-01T00:04:00Z", "evaluation_interval": "1m",
                     "sample_interval": "1m", "rule_files": ["rules.yml"], "allow_nonfinite_samples": True,
                     "expectations": [{"at": f"{minute}m", "alertname": name, "alerts": [{"labels": {}, "annotations": {}}]}
                                      for minute, name in enumerate(expressions, 1)]}
        self.config.write_text(json.dumps(self.spec))
        self.primary = ["0", "NaN", "+Inf", "-Inf", "0"]
        self.raw.write_text(json.dumps(matrix(samples("ratio", self.primary), samples("context", ["1"] * 5),
                                               samples("other", ["1", "1", "+Inf", "1", "1"]))))
        # Query ranges overlap. The equivalent finite spelling and canonical nonfinite tokens each count once.
        duplicate = samples("ratio", ["0.00", "NaN", "+Inf", "-Inf"])
        duplicate["values"] += [[START - 1, "NaN"], [START + 241, "-Inf"]]
        self.overlap.write_text(json.dumps(matrix(duplicate)))
        self.sources = ("--matrix", self.raw, "--matrix", self.overlap)

    def cli(self, *args, cwd=None, status=0):
        result = subprocess.run([sys.executable, CLI, *args], cwd=cwd or self.root, capture_output=True, timeout=25)
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        return result

    def assert_counts(self, report):
        self.assertEqual(report["nonfinite_samples"], COUNTS)
        self.assertTrue(all(type(count) is int for count in report["nonfinite_samples"].values()))
        self.assertEqual((report["series_count"], report["sample_count"]), (3, 15))

    def assert_coverage(self, report):
        self.assert_counts(report)
        by_name = {row["series"]: row for row in report["series"]}
        self.assertEqual(by_name["ratio"]["nonfinite_samples"], {"NaN": 1, "+Inf": 1, "-Inf": 1})
        self.assertEqual(by_name["other"]["nonfinite_samples"], {"NaN": 0, "+Inf": 1, "-Inf": 0})
        self.assertNotIn("nonfinite_samples", by_name["context"])
        self.assertTrue(report["gate"]["passed"])
        self.assertTrue(report["required_metrics"]["passed"])

    def test_capture_inspect_and_snapshot_agree_on_distinct_in_window_values(self):
        coverage = ("--require-metric", "ratio", "--max-gap", "1m")
        report = json.loads(self.cli("inspect", self.config, *self.sources, *coverage, "--format", "json").stdout)
        self.assert_coverage(report)
        snapshot = self.root / "snapshot.json"
        self.cli("snapshot", self.config, *self.sources, "--output", snapshot)
        rows = json.loads(snapshot.read_bytes())["data"]["result"]
        series = next(row for row in rows if row["metric"]["__name__"] == "ratio")
        self.assertEqual(series["values"], [[START + 60 * i, value] for i, value in enumerate(self.primary)])

        summary = self.cli(self.config, *self.sources, *coverage, "--output", self.fixture, "--summary-format", "json")
        self.assert_counts(json.loads(summary.stdout))
        self.config.write_text(json.dumps({**self.spec, "sample_interval": "auto"}))
        auto = self.root / "auto.yml"
        summary = self.cli(self.config, "--matrix", snapshot, "--output", auto, "--summary-format", "json")
        self.assert_counts(json.loads(summary.stdout))
        self.assertEqual(auto.read_bytes(), self.fixture.read_bytes())
        group, = json.loads(self.fixture.read_bytes())["tests"]
        self.assertEqual(next(row["values"] for row in group["input_series"] if row["series"] == "ratio"),
                         "0 NaN +Inf -Inf 0")

    @unittest.skipUnless(PROMTOOL, "requires promtool")
    def test_native_nan_and_infinity_alerts_survive_offline_bundle_regeneration(self):
        policy = ("--max-gap", "1m", "--require-metric", "ratio")
        archive = self.root / "capture.zip"
        self.cli("bundle", self.config, *self.sources, *policy, "--output", archive)
        self.config.unlink()
        self.raw.unlink()
        self.overlap.unlink()
        extracted = self.root / "relocated"
        with ZipFile(archive) as contents:
            self.assertIs(json.loads(contents.read("incident.json"))["allow_nonfinite_samples"], True)
            self.assert_counts(json.loads(contents.read("capture.json")))
            self.assert_coverage(json.loads(contents.read("coverage.json")))
            contents.extractall(extracted)
        verified = json.loads(self.cli("verify-bundle", archive, *policy, "--format", "json").stdout)
        self.assert_coverage(verified["coverage"])
        regenerated = self.cli("incident.json", "--matrix", "incident.matrix.json", *policy,
                               "--output", "regenerated.yml", "--summary-format", "json", cwd=extracted)
        self.assert_counts(json.loads(regenerated.stdout))
        self.assertEqual((extracted / "regenerated.yml").read_bytes(), (extracted / "incident.test.yml").read_bytes())
        replay = subprocess.run([PROMTOOL, "test", "rules", "regenerated.yml"], cwd=extracted,
                                capture_output=True, timeout=30)
        self.assertEqual(replay.returncode, 0, replay.stdout + replay.stderr)

    def test_default_disabled_and_non_boolean_settings_never_publish_an_output(self):
        del self.spec["allow_nonfinite_samples"]
        archive = self.root / "capture.zip"
        snapshot = self.root / "snapshot.json"
        formats = [((), ("--output", self.fixture), 1), (("snapshot",), ("--output", snapshot), 1),
                   (("inspect",), ("--format", "json"), 2), (("bundle",), ("--output", archive), 1)]
        for option in ({}, {"allow_nonfinite_samples": False}, {"allow_nonfinite_samples": None},
                       {"allow_nonfinite_samples": 1}, {"allow_nonfinite_samples": "true"}):
            self.config.write_text(json.dumps({**self.spec, **option}))
            malformed = type(option.get("allow_nonfinite_samples", False)) is not bool
            if malformed:
                # A malformed opt-in must fail even when every sample is finite.
                self.raw.write_text(json.dumps(matrix(samples("ratio", ["1"] * 5))))
            for command, flags, status in formats:
                with self.subTest(option=option, command=command):
                    failed = self.cli(*command, self.config, "--matrix", self.raw, *flags, status=status)
                    self.assertTrue(failed.stderr.strip())
                    if malformed:
                        self.assertIn(b"allow_nonfinite_samples", failed.stderr)
                    self.assertFalse(failed.stdout)
                    self.assertFalse(any(path.exists() for path in (archive, snapshot, self.fixture)))

    def test_verifier_recomputes_coverage_using_the_bundled_capture_policy(self):
        archive = self.root / "permitted.zip"
        self.cli("bundle", self.config, *self.sources, "--output", archive)
        with ZipFile(archive) as source:
            members = {name: source.read(name) for name in source.namelist()}
        # Preserve integrity and the previously computed coverage, changing just the bundled policy.
        config = json.loads(members["incident.json"])
        del config["allow_nonfinite_samples"]
        members["incident.json"] = json.dumps(config).encode()
        manifest = json.loads(members["manifest.json"])
        manifest["files"]["incident.json"] = hashlib.sha256(members["incident.json"]).hexdigest()
        members["manifest.json"] = json.dumps(manifest).encode()
        other = self.root / "default-policy.zip"
        with ZipFile(other, "w") as changed:
            for name, data in members.items():
                changed.writestr(name, data)
        self.cli("verify-bundle", other, "--format", "json")
        failed = self.cli("verify-bundle", other, "--require-metric", "ratio", status=2)
        self.assertIn(b"finite", failed.stderr)

    def test_noncanonical_tokens_and_conflicting_overlaps_still_fail_with_opt_in(self):
        for unsupported in ("nan", "+NaN", "inf", "Inf", "Infinity", " -Inf", "+Inf ", "1e400", "stale", "_"):
            with self.subTest(value=unsupported):
                self.raw.write_text(json.dumps(matrix(samples("ratio", [unsupported]))))
                self.cli(self.config, "--matrix", self.raw, "--output", self.fixture, status=1)
                self.assertFalse(self.fixture.exists())
        for first, second in (("NaN", "+Inf"), ("+Inf", "-Inf"), ("2", "-Inf"), ("NaN", "2")):
            with self.subTest(first=first, second=second):
                self.raw.write_text(json.dumps(matrix(samples("ratio", [first]))))
                self.overlap.write_text(json.dumps(matrix(samples("ratio", [second]))))
                error = self.cli(self.config, *self.sources, "--output", self.fixture, status=1)
                self.assertIn(b"conflicting", error.stderr)
                self.assertFalse(self.fixture.exists())

    def test_finite_only_capture_retains_report_and_fixture_shape(self):
        self.raw.write_text(json.dumps(matrix(samples("ratio", ["1"] * 5))))
        outputs = []
        spec = {key: value for key, value in self.spec.items() if key != "allow_nonfinite_samples"}
        for index, option in enumerate(({}, {"allow_nonfinite_samples": False}, {"allow_nonfinite_samples": True})):
            self.config.write_text(json.dumps({**spec, **option}))
            fixture = self.root / f"{index}.yml"
            summary = json.loads(self.cli(self.config, "--matrix", self.raw, "--summary-format", "json", "--output", fixture).stdout)
            coverage = json.loads(self.cli("inspect", self.config, "--matrix", self.raw, "--format", "json").stdout)
            self.assertNotIn("nonfinite_samples", summary)
            self.assertNotIn("nonfinite_samples", coverage)
            self.assertNotIn("nonfinite_samples", coverage["series"][0])
            outputs.append(fixture.read_bytes())
        self.assertEqual(len(set(outputs)), 1)


if __name__ == "__main__":
    unittest.main()
