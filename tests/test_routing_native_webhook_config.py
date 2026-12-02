from contextlib import contextmanager
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.request import build_opener, ProxyHandler


CLI = Path(__file__).resolve().parents[1] / "incident_to_promtool.py"
ALERTMANAGER = shutil.which(os.environ.get("ALERTMANAGER", ""))
AMTOOL = shutil.which(os.environ.get("AMTOOL", ""))
HAS_ENGINE = ALERTMANAGER and AMTOOL and importlib.util.find_spec("yaml")


@contextmanager
def running_alertmanager(root):
    """Launch the selected official binary on an ephemeral loopback port with before.yml."""
    log = root / "server.log"
    command = [ALERTMANAGER, "--cluster.listen-address=", "--web.listen-address=127.0.0.1:0", "--log.format=json",
               "--config.file=before.yml", "--storage.path=state"]
    http = build_opener(ProxyHandler({}))
    with log.open("wb") as output:
        server = subprocess.Popen(command, cwd=root, stdout=output, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and server.poll() is None:
                # Both supported releases log the port assigned by the kernel.
                address = re.search(rb'"address":"(127\.0\.0\.1:\d+)"', log.read_bytes())
                if address:
                    url = "http://" + address[1].decode()
                    try:
                        with http.open(url + "/-/ready", timeout=1):
                            break
                    except OSError:
                        pass  # The listener can start before the configuration is available.
                time.sleep(0.05)
            else:
                raise AssertionError("Alertmanager did not become ready:\n" + log.read_text(errors="replace"))
            yield http, url
        finally:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()


def rendered_receivers(root):
    import yaml

    with running_alertmanager(root) as (http, url):
        with http.open(url + "/api/v2/status", timeout=2) as response:
            return yaml.safe_load(json.load(response)["config"]["original"])["receivers"]


@unittest.skipUnless(HAS_ENGINE, "needs ALERTMANAGER, AMTOOL and PyYAML")
class NativeWebhookConfigTests(unittest.TestCase):
    def test_resolved_webhook_losses_match_live_server_configuration(self):
        entries = {
            "omitted": "{url: &target 'http://127.0.0.1:1/unused'}",
            "explicit-on": "&enabled {url: *target, send_resolved: true}",
            "explicit-off": "&disabled {url: *target, send_resolved: false}",
            "explicit-null": "{url: *target, send_resolved: null}",
            "merge-first": "{<<: *enabled, send_resolved: false}",
            "merge-last": "{send_resolved: false, <<: *enabled}",
            "merge-applied-twice": "{<<: *enabled, send_resolved: true, <<: *disabled}",
            "merge-applied-twice-reversed": "{<<: *disabled, send_resolved: false, <<: *enabled}",
            "sequence-on-first": "{<<: [*enabled, *disabled]}",
            "sequence-off-first": "{<<: [*disabled, *enabled]}",
        }
        route = {"receiver": "omitted", "routes": [{"receiver": name, "continue": True} for name in entries]}
        before = ["route: " + json.dumps(route), "receivers:"]
        for name, hook in entries.items():
            before.extend([f"- name: {name}", "  webhook_configs:", "  - " + hook])
        disabled = {"url": "http://127.0.0.1:1/unused", "send_resolved": False}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "before.yml").write_text("\n".join(before) + "\n", encoding="utf-8")
            after = {"route": route, "receivers": [{"name": name, "webhook_configs": [disabled]} for name in entries]}
            (root / "after.yml").write_text(json.dumps(after), encoding="utf-8")
            (root / "capture.json").write_text('{"alerts":[{"labels":{"alertname":"Payment"}}]}', encoding="utf-8")

            # No alerts are posted to the server. Its status reports the effective, decoded configuration.
            native = {r["name"]: r["webhook_configs"][0]["send_resolved"] for r in rendered_receivers(root)}
            self.assertEqual(set(native), set(entries))
            self.assertTrue(native["omitted"])
            self.assertFalse(native["explicit-null"])
            proc = subprocess.run([sys.executable, CLI, "compare-routing", "capture.json", "--before", "before.yml",
                                   "--after", "after.yml", "--fail-on", "resolved-webhook-loss", "--amtool", AMTOOL,
                                   "--format", "json"], cwd=root, capture_output=True, timeout=30)
            self.assertEqual(proc.returncode, 1, proc.stderr.decode(errors="replace"))
            alert, = json.loads(proc.stdout)["webhooks"][0]["alerts"]
            self.assertEqual(set(alert["before_receivers"]), set(native))
            expected = [{"receiver": name, "before": 1, "after": 0, "removed": 1}
                        for name in sorted(native) if native[name]]
            self.assertEqual(alert["resolved_webhook_losses"], expected)
