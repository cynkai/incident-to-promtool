from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.request import Request

if __package__:
    from .test_routing_native_webhook_config import AMTOOL, CLI, HAS_ENGINE, running_alertmanager
else:
    from test_routing_native_webhook_config import AMTOOL, CLI, HAS_ENGINE, running_alertmanager


class WebhookSink(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if len(json.loads(body)["alerts"]) == 2:
            self.server.grouped[self.path] = body
        self.send_response(200)
        self.end_headers()


@unittest.skipUnless(HAS_ENGINE, "needs ALERTMANAGER, AMTOOL and PyYAML")
class NativeWebhookReceiverTests(unittest.TestCase):
    def test_observed_receiver_is_one_of_each_grouped_alerts_matched_receivers(self):
        primary = "pay.ops+primary[eu] #1"
        before = "before.yml"
        after = "only-east.yml"
        with tempfile.TemporaryDirectory() as temp, HTTPServer(("127.0.0.1", 0), WebhookSink) as sink:
            root = Path(temp)
            endpoint = f"http://127.0.0.1:{sink.server_port}"
            page_route = {"receiver": primary, "matchers": ['team="payments"']}
            config = {
                "route": {"receiver": "fallback", "group_by": ["team"], "group_wait": "200ms", "group_interval": "250ms",
                          "repeat_interval": "2h", "routes": [
                              {"receiver": "audit", "continue": True, "matchers": ['team="payments"']}, page_route]},
                "receivers": [{"name": "fallback"},
                              {"name": primary, "webhook_configs": [{"url": endpoint + "/oncall"}]},
                              {"name": "audit", "webhook_configs": [{"url": endpoint + "/audit"}]}],
            }
            (root / before).write_text(json.dumps(config), encoding="utf-8")
            sink.grouped = {}
            with running_alertmanager(root) as (http, url):
                labels = [{"alertname": "PaymentDelay", "team": "payments", "region": region} for region in ("east", "west")]
                request = Request(url + "/api/v2/alerts", json.dumps([{"labels": row} for row in labels]).encode(),
                                  headers={"Content-Type": "application/json"})
                with http.open(request, timeout=5) as response:
                    self.assertEqual(response.status, 200)
                deadline = time.monotonic() + 10
                while len(sink.grouped) < 2 and time.monotonic() < deadline:
                    sink.timeout = max(0, deadline - time.monotonic())
                    sink.handle_request()
                self.assertEqual(set(sink.grouped), {"/oncall", "/audit"})
                with http.open(url + "/api/v2/alerts", timeout=5) as response:
                    api_alerts = json.load(response)
                self.assertCountEqual([a["labels"] for a in api_alerts], labels)
                for alert in api_alerts:
                    self.assertEqual({r["name"] for r in alert["receivers"]}, {"audit", primary})

            # The API exposes literal names. On the wire Alertmanager escapes Go regexp metacharacters.
            oncall = json.loads(sink.grouped["/oncall"])
            self.assertEqual(oncall["receiver"], r"pay\.ops\+primary\[eu\] #1")
            self.assertEqual(json.loads(sink.grouped["/audit"])["receiver"], "audit")

            def prepare(payload, *options, status=0):
                run = subprocess.run([sys.executable, CLI, "prepare-routing-capture", "-", "--amtool", AMTOOL, *options],
                                     cwd=root, input=payload, capture_output=True, timeout=30)
                self.assertEqual(run.returncode, status, run.stderr)
                return run

            for payload in sink.grouped.values():
                notification = json.loads(payload)
                delivered = [alert["labels"] for alert in notification["alerts"]]
                self.assertEqual(notification["groupLabels"], {"team": "payments"})
                self.assertCountEqual(delivered, labels)
                fixture = json.loads(prepare(payload, "--verify-webhook-receiver", before).stdout)
                self.assertEqual(fixture, {"version": "4", "alerts": [{"labels": row} for row in delivered]})

            page_route["matchers"].append('region="east"')
            (root / after).write_text(json.dumps(config), encoding="utf-8")
            # Plain projection preserves the candidate's routes, including the unintended reroute.
            prepare(sink.grouped["/oncall"], "--verify-config", after)
            prepare(sink.grouped["/audit"], "--verify-webhook-receiver", after)
            failed = prepare(sink.grouped["/oncall"], "--verify-webhook-receiver", after,
                             "--output", "rejected.json", status=1)
            west = next(i for i, row in enumerate(oncall["alerts"], 1) if row["labels"]["region"] == "west")
            self.assertIn(f"alert {west}".encode(), failed.stderr)
            self.assertEqual(failed.stdout, b"")
            self.assertFalse((root / "rejected.json").exists())


if __name__ == "__main__":
    unittest.main()
