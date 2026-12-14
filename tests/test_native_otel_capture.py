from contextlib import contextmanager
from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from urllib.request import ProxyHandler, build_opener


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "incident_to_promtool.py"
DEMO = ROOT / "demo" / "otel"
PROMETHEUS = shutil.which(os.environ.get("PROMETHEUS", "prometheus"))
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))


@contextmanager
def backfilled_server(root):
    (root / "prometheus.yml").write_text("scrape_configs: []\n", encoding="utf-8")
    http = build_opener(ProxyHandler({}))
    log = root / "server.log"
    with log.open("wb") as output:
        proc = subprocess.Popen([PROMETHEUS, "--storage.tsdb.path=data", "--config.file=prometheus.yml",
                                 "--web.listen-address=127.0.0.1:0", "--log.format=json"],
                                cwd=root, stdout=output, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and proc.poll() is None:
                # Wait for the address assigned by the kernel, then for TSDB startup.
                bind = re.search(rb'"address":"(127\.0\.0\.1:[1-9]\d*)"', log.read_bytes())
                if bind:
                    url = "http://" + bind[1].decode()
                    try:
                        with http.open(url + "/-/ready", timeout=1):
                            break
                    except OSError:
                        pass
                time.sleep(0.05)
            else:
                raise AssertionError("Prometheus did not become ready:\n" + log.read_text(errors="replace"))
            yield url
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


@unittest.skipUnless(PROMETHEUS and PROMTOOL and importlib.util.find_spec("yaml"), "needs prometheus, promtool and PyYAML")
class NativeOtelCaptureTests(unittest.TestCase):
    def test_live_planner_selects_utf8_series_and_captured_templates_replay(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            env = dict(os.environ, NO_PROXY="127.0.0.1", no_proxy="127.0.0.1")
            env.pop("PROMETHEUS_BEARER_TOKEN", None)

            def run(*args):
                result = subprocess.run(args, cwd=root, env=env, capture_output=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
                return result.stdout

            def demo_text(name):
                return (DEMO / name).read_text(encoding="utf-8").replace("k8s.namespace.name", "배치.리전")

            for name in ("before.rules.yml", "after.rules.yml"):
                (root / name).write_text(demo_text(name), encoding="utf-8")
            config = json.loads(demo_text("demo.json"))
            start = (int(time.time()) // 30) * 30 - 10800
            config["start"] = datetime.fromtimestamp(start, timezone.utc).isoformat()
            config["end"] = datetime.fromtimestamp(start + 180, timezone.utc).isoformat()
            values = ["0.2", "0.92", "0.93", "0.94", "0.93", "0.91", "0.90"]
            lines = []
            for mode in ("user", "idle"):
                series = '{"system.cpu.utilization","배치.리전"="checkout","cpu.mode"="' + mode + '"}'
                lines.extend(f"{series} {value} {start + i * 30}" for i, value in enumerate(values))
            (root / "samples.om").write_text("\n".join([*lines, "# EOF", ""]), encoding="utf-8")
            run(PROMTOOL, "tsdb", "create-blocks-from", "openmetrics", "samples.om", "data")

            with backfilled_server(root) as url:
                plan = run(sys.executable, CLI, "plan-capture", "after.rules.yml", "--alertname", "CpuUtilizationHigh",
                           "--prometheus-url", url)
                config["selectors"] = json.loads(plan)["selectors"]
                (root / "incident.json").write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
                run(sys.executable, CLI, "incident.json", "--prometheus-url", url, "--output", "live.test.yml")
                summary = run(sys.executable, CLI, "record", "incident.json", "--prometheus-url", url,
                              "--alertname", "CpuUtilizationHigh", "--output", "recorded.test.yml",
                              "--promtool", PROMTOOL, "--summary-format", "json")
            # The test must still work with the server stopped. The original 90s
            # expectation also applies to the newly recorded first firing at 60s.
            run(PROMTOOL, "test", "rules", "recorded.test.yml")
            recorded = json.loads((root / "recorded.test.yml").read_bytes())["tests"][0]
            self.assertEqual(json.loads(summary)["recording"]["added_checkpoints"], 5)
            self.assertEqual(len(recorded["alert_rule_test"]), 7)
            first = recorded["alert_rule_test"][2]
            self.assertEqual(first["eval_time"], "60s")
            expected = config["expectations"][1]["alerts"][0]
            self.assertEqual(first["exp_alerts"], [{"exp_labels": expected["labels"],
                                                    "exp_annotations": expected["annotations"]}])
            series, = json.loads((root / "live.test.yml").read_bytes())["tests"][0]["input_series"]
            self.assertEqual(recorded["input_series"], [series])
            self.assertIn('"cpu.mode"="user"', series["series"])
            self.assertIn('"배치.리전"="checkout"', series["series"])
            self.assertEqual(list(map(float, series["values"].split())), list(map(float, values)))
            run(sys.executable, CLI, "compare", "live.test.yml", "--before", "before.rules.yml", "--after",
                "after.rules.yml", "--promtool", PROMTOOL, "--json-report", "review.json")
            report = json.loads((root / "review.json").read_bytes())
            self.assertEqual(report["summary"]["fixed"], 1)
            change, = report["fixtures"][0]["changes"]
            self.assertIn("High CPU in checkout (production)", change["before_diagnostic"])
            self.assertIn("https://prometheus.example.invalid/staging/alerts", change["before_diagnostic"])


if __name__ == "__main__":
    unittest.main()
