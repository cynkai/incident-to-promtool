import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from urllib.parse import urlencode
from urllib.request import ProxyHandler, build_opener
from zipfile import ZipFile

if __package__:
    from .test_native_otel_capture import CLI, PROMETHEUS, PROMTOOL, backfilled_server
else:
    from test_native_otel_capture import CLI, PROMETHEUS, PROMTOOL, backfilled_server


@unittest.skipUnless(PROMETHEUS and PROMTOOL, "needs prometheus and promtool")
class NativeNonfiniteCaptureTests(unittest.TestCase):
    def test_live_special_values_and_gap_replay_from_snapshot_and_portable_bundle(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            env = dict(os.environ, NO_PROXY="127.0.0.1", no_proxy="127.0.0.1")
            env.pop("PROMETHEUS_BEARER_TOKEN", None)

            def run(*args, cwd=root, status=0):
                result = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, status, f"{result.stdout}\n{result.stderr}")
                return result

            samples = [
                (1735689600, "1"),
                (1735689660, "NaN"),
                (1735689780, "+Inf"),
                (1735689840, "-Inf"),
            ]
            lines = [f"error_ratio {value} {timestamp}\n" for timestamp, value in samples]
            (root / "samples.om").write_text("".join(lines) + "# EOF\n", encoding="utf-8")
            run(PROMTOOL, "tsdb", "create-blocks-from", "openmetrics", "samples.om", "data")

            # At 2m the scrape is missing. PromQL still sees the ordinary NaN from 1m.
            rules = [
                ("RatioUndefined", "error_ratio != error_ratio", {1, 2}),
                ("RatioHigh", "error_ratio > 100", {3}),
                ("RatioLow", "error_ratio < -100", {4}),
                ("RatioAbsent", "absent(error_ratio)", set()),
            ]
            rule_group = {"name": "ratios", "rules": [{"alert": name, "expr": expr} for name, expr, _ in rules]}
            (root / "rules.yml").write_text(json.dumps({"groups": [rule_group]}), encoding="utf-8")
            config = {
                "start": "2025-01-01T00:00:00Z", "end": "2025-01-01T00:04:00Z",
                "sample_interval": "1m", "evaluation_interval": "1m",
                "selectors": ["error_ratio"], "rule_files": ["rules.yml"],
                "expectations": [
                    {"at": f"{minute}m", "alertname": name,
                     "alerts": [{"labels": {}}] if minute in firing_minutes else []}
                    for name, _, firing_minutes in rules for minute in range(5)
                ],
            }
            config_path = root / "incident.json"
            config_path.write_text(json.dumps(config), encoding="utf-8")
            cli = (sys.executable, CLI)
            with backfilled_server(root) as url:
                http = build_opener(ProxyHandler({}))
                for name, expr, firing_minutes in rules:
                    params = urlencode({"query": expr, "start": samples[0][0], "end": samples[-1][0], "step": 60})
                    with http.open(f"{url}/api/v1/query_range?{params}", timeout=5) as response:
                        result = json.load(response)["data"]["result"]
                    actual = {timestamp for series in result for timestamp, _ in series["values"]}
                    self.assertEqual(actual, {samples[0][0] + minute * 60 for minute in firing_minutes}, name)

                rejected = run(*cli, "incident.json", "--prometheus-url", url, "--output", "strict.yml", status=1)
                self.assertIn("finite", rejected.stderr)
                self.assertFalse((root / "strict.yml").exists())
                config["allow_nonfinite_samples"] = True
                config_path.write_text(json.dumps(config), encoding="utf-8")
                run(*cli, "incident.json", "--prometheus-url", url, "--output", "live.yml")
                run(*cli, "snapshot", "incident.json", "--prometheus-url", url, "--output", "matrix.json")

            snapshot = root / "matrix.json"
            series, = json.loads(snapshot.read_bytes())["data"]["result"]
            self.assertEqual(series["metric"], {"__name__": "error_ratio"})
            self.assertEqual(series["values"], [list(sample) for sample in samples])
            run(*cli, "incident.json", "--matrix", snapshot, "--output", "offline.yml")
            fixture_bytes = (root / "offline.yml").read_bytes()
            self.assertEqual(fixture_bytes, (root / "live.yml").read_bytes())
            input_series, = json.loads(fixture_bytes)["tests"][0]["input_series"]
            self.assertEqual(input_series["values"], "1 NaN _ +Inf -Inf")
            run(PROMTOOL, "test", "rules", "offline.yml")

            run(*cli, "bundle", "incident.json", "--matrix", snapshot, "--output", "bundle.zip")
            run(*cli, "verify-bundle", "bundle.zip", "--require-metric", "error_ratio", "--max-gap", "2m")
            relocated = root / "relocated"
            with ZipFile(root / "bundle.zip") as archive:
                self.assertEqual(archive.read("incident.matrix.json"), snapshot.read_bytes())
                self.assertIs(json.loads(archive.read("incident.json"))["allow_nonfinite_samples"], True)
                archive.extractall(relocated)
            run(*cli, "incident.json", "--matrix", "incident.matrix.json", "--output", "regenerated.yml", cwd=relocated)
            self.assertEqual((relocated / "regenerated.yml").read_bytes(), (relocated / "incident.test.yml").read_bytes())
            run(PROMTOOL, "test", "rules", "regenerated.yml", cwd=relocated)


if __name__ == "__main__":
    unittest.main()
