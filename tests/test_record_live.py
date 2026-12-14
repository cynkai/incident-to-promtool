import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile

if __package__:
    from .test_plan_capture import binary, number, selector
else:
    from test_plan_capture import binary, number, selector


CLI = Path(__file__).resolve().parents[1] / "incident_to_promtool.py"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))
YAML = importlib.util.find_spec("yaml")
TOKEN = "mounted-test-token"
FALLBACK = "environment-test-token"
WINDOW = ("--start", "2025-01-01T00:00:00Z", "--end", "2025-01-01T00:01:00Z")
RAW = 'queue{job="checkout"}'
ALERT_EXPR = "queue:depth > 1"
PLAN = [
    ("POST", "/tenant/api/v1/parse_query", {"query": [expr]}) for expr in (ALERT_EXPR, RAW)
]


def sample_request(raw):
    return "GET", "/tenant/api/v1/query", {"query": [raw + "[60001ms]"], "time": ["2025-01-01T00:01:00+00:00"]}


@unittest.skipUnless(PROMTOOL, "needs promtool")
class RecordLiveTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.output = self.root / "saved.test.yml"
        (self.root / "credential.txt").write_text(TOKEN + "\n", encoding="ascii")
        (self.root / "baseline.yml").write_text(f"""groups:
- name: queues
  rules:
  - record: queue:depth
    expr: {RAW}
  - alert: Target
    expr: {ALERT_EXPR}
  - alert: Unselected
    expr: unrelated_metric
""", encoding="utf-8")

    def capture(self, *args, isolated=False, fail_dependency=False, change_rule=False, status=0):
        calls = []
        rule = self.root / "baseline.yml"
        responses = {
            ALERT_EXPR: binary(">", selector("queue:depth"), number(1)),
            RAW: selector("queue", ("job", "=", "checkout")),
        }

        class Handler(BaseHTTPRequestHandler):
            def serve(self):
                target = urlsplit(self.path)
                form = target.query
                if self.command == "POST":
                    form = self.rfile.read(int(self.headers["Content-Length"])).decode("ascii")
                params = parse_qs(form)
                calls.append((self.command, target.path, params, self.headers.get("Authorization")))
                query, = params["query"]
                if self.command == "POST" and (query not in responses or (fail_dependency and query == RAW)):
                    status, payload = 422, {"status": "error", "error": f"parse failed for {TOKEN}"}
                elif self.command == "POST":
                    status, payload = 200, {"status": "success", "data": responses[query]}
                else:
                    if change_rule:
                        rule.write_bytes(rule.read_bytes() + b"# edited during capture\n")
                    name = "queue" if query.startswith(RAW) else "spare"
                    series = {"metric": {"__name__": name, "job": "checkout"},
                              "values": [[1735689600, "0"], [1735689660, "2"]]}
                    status, payload = 200, {"status": "success", "data": {"resultType": "matrix", "result": [series]}}
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_POST = do_GET = serve

            def log_message(self, *_args):
                pass

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
            worker.start()
            try:
                host, port = server.server_address
                flags = ["-E", "-S"] if isolated else []
                result = subprocess.run([
                    sys.executable, *flags, CLI, "record", "--prometheus-url", f"http://{host}:{port}/tenant",
                    "--bearer-token-file", "credential.txt", "--rule-file", "baseline.yml", "--alertname", "Target",
                    "--promtool", PROMTOOL, "--summary-format", "json", *args,
                ], env=dict(os.environ, no_proxy=host, NO_PROXY=host, PROMETHEUS_BEARER_TOKEN=FALLBACK),
                    cwd=self.root, capture_output=True, text=True, timeout=30)
            finally:
                server.shutdown()
                worker.join(timeout=5)
        self.assertNotIn("Traceback", result.stderr)
        for *_, authorization in calls:
            self.assertEqual(authorization, f"Bearer {TOKEN}")
        self.assertEqual(result.returncode, status, result.stderr)
        if not result.returncode:
            summary = json.loads(result.stdout)
            self.assertEqual(summary["checkpoint_count"], 2)
            self.assertEqual(summary["recording"]["source"], {
                "kind": "prometheus", "window": "explicit",
                "selector_mode": "auto" if "--auto-selectors" in args else "explicit",
                "selector_count": sum(call[0] == "GET" for call in calls),
            })
        else:
            self.assertEqual(result.stdout, "")
        return [call[:3] for call in calls], result

    def record(self, *args, **kwargs):
        calls, result = self.capture("--output", self.output, *args, **kwargs)
        fixture = self.output.read_text(encoding="utf-8") if self.output.exists() else ""
        for secret in (TOKEN, FALLBACK, "credential.txt"):
            self.assertNotIn(secret, result.stdout + result.stderr + fixture)
        if not result.returncode:
            checks = json.loads(fixture)["tests"][0]["alert_rule_test"]
            self.assertEqual([len(check["exp_alerts"]) for check in checks], [0, 1])
        else:
            self.assertFalse(self.output.exists())
        return calls, result.stderr

    @unittest.skipUnless(YAML, "needs PyYAML")
    def test_plans_only_selected_dependencies_and_fetches_only_the_raw_series(self):
        calls, _ = self.record(*WINDOW, "--auto-selectors")
        self.assertEqual(calls, [*PLAN, sample_request(RAW)])

    @unittest.skipUnless(YAML, "needs PyYAML")
    def test_bundle_uses_one_authenticated_capture_and_only_portable_metadata(self):
        rules = (self.root / "baseline.yml").read_bytes()
        calls, result = self.capture(*WINDOW, "--auto-selectors", "--bundle", "incident.zip")
        self.assertEqual(calls, [*PLAN, sample_request(RAW)])
        with ZipFile(self.root / "incident.zip") as archive:
            contents = {name: archive.read(name) for name in archive.namelist()}
        self.assertEqual(contents["rules/rules-1.yml"], rules)
        self.assertEqual(contents["capture.json"], result.stdout.encode())
        summary = json.loads(result.stdout)
        self.assertEqual(summary["recording"]["rule_files"], [
            {"path": "rules/rules-1.yml", "sha256": hashlib.sha256(rules).hexdigest()}
        ])
        config = json.loads(contents["incident.json"])
        self.assertEqual(config["rule_files"], ["rules/rules-1.yml"])
        self.assertNotIn("selectors", config)
        for query in (RAW, ALERT_EXPR):
            self.assertNotIn(query, str((config, summary)))
        payload = b"\n".join(contents.values()) + result.stderr.encode()
        for private in (TOKEN, FALLBACK, "credential.txt", "127.0.0.1", "/tenant", str(self.root), "baseline.yml"):
            self.assertNotIn(private.encode(), payload)

    @unittest.skipUnless(YAML, "needs PyYAML")
    def test_rule_edit_after_selector_planning_prevents_bundle_publication(self):
        calls, result = self.capture(*WINDOW, "--auto-selectors", "--bundle", "incident.zip",
                                     change_rule=True, status=1)
        self.assertEqual(calls, [*PLAN, sample_request(RAW)])
        self.assertIn("rule file changed while recording", result.stderr)
        self.assertFalse((self.root / "incident.zip").exists())

    @unittest.skipUnless(YAML, "needs PyYAML")
    def test_planning_failure_stops_before_capture_and_redacts_the_server_error(self):
        calls, error = self.record(*WINDOW, "--auto-selectors", fail_dependency=True, status=1)
        self.assertEqual(calls, PLAN)
        self.assertIn("422", error)

    def test_explicit_selectors_query_without_yaml_or_expression_parsing(self):
        calls, _ = self.record(*WINDOW, "--selector", RAW, "--selector", "spare", isolated=True)
        self.assertCountEqual(calls, [sample_request(RAW), sample_request("spare")])

    def test_missing_planner_dependency_fails_before_any_request(self):
        calls, error = self.record(*WINDOW, "--auto-selectors", isolated=True, status=1)
        self.assertEqual(calls, [])
        self.assertIn("PyYAML", error)

    def test_invalid_live_options_fail_without_sending_rules_or_fetching_samples(self):
        for options in (
            WINDOW, ("--auto-selectors",), (*WINDOW[:2], "--auto-selectors"),
            (*WINDOW[2:], "--selector", RAW), (*WINDOW, "--selector", RAW, "--auto-selectors"),
        ):
            with self.subTest(options=options):
                calls, _ = self.record(*options, status=2)
                self.assertEqual(calls, [])

    def test_tick_budget_is_enforced_before_contacting_the_query_parser(self):
        calls, error = self.record(*WINDOW, "--auto-selectors", "--evaluation-interval", "1ms", status=1)
        self.assertEqual(calls, [])
        self.assertIn("10,000", error)
