from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from threading import Thread
import unittest


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "incident_to_promtool.py"
AMTOOL = shutil.which(os.environ.get("AMTOOL", "amtool"))
HAS_ENGINE = AMTOOL and importlib.util.find_spec("yaml")
API = ("--input-format", "alertmanager-api")
AUDIT = ROOT / "demo/payment-routing-audit.yml"
OVERLAP = ROOT / "demo/payment-routing-overlap.yml"
SINGLE = ROOT / "demo/payment-routing.yml"


class PrepareRoutingAPITests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.export = self.root / "saved alerts.json"
        self.output = self.root / "routing fixture.json"
        self.page = {"alertname": "PaymentErrorsHigh", "severity": "page", "cluster": "demo-cluster"}
        self.warning = {"alertname": "PaymentErrorsHigh", "severity": "warning"}
        self.rows = [
            {"labels": self.warning, "receivers": [{"name": "payments-triage"}], "status": {"state": "suppressed"}},
            {"labels": self.page, "receivers": [{"name": "payments-oncall"}, {"name": "payments-audit"},
                                                {"name": "payments-oncall"}],
             "annotations": {"summary": "private annotation"}, "generatorURL": "https://example.invalid/private"},
        ]
        self.export.write_text(json.dumps(self.rows), encoding="utf-8")

    def prepare(self, path, *args, status=0, stdin=None, no_site=False):
        command = [sys.executable, *(["-S"] if no_site else []), CLI, "prepare-routing-capture", path, *args]
        result = subprocess.run(command, cwd=self.root, input=stdin, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        self.assertNotIn(b"private annotation", result.stdout + result.stderr)
        self.assertNotIn(b"example.invalid/private", result.stdout + result.stderr)
        if status:
            self.assertEqual(result.stdout, b"")
            self.assertTrue(result.stderr.strip())
        return result

    def test_api_rows_keep_order_and_multiplicity_and_emit_a_webhook_compatible_fixture(self):
        rows = [*self.rows, self.rows[1], {"labels": {}, "receivers": None}]
        data = json.dumps(rows).encode()
        converted = self.prepare("-", *API, stdin=data, no_site=True)
        labels = [self.warning, self.page, self.page, {}]
        self.assertEqual(json.loads(converted.stdout), {"version": "4", "alerts": [{"labels": row} for row in labels]})
        self.assertEqual(self.prepare("-", stdin=converted.stdout, no_site=True).stdout, converted.stdout)
        self.prepare("-", *API, "--keep-label", "severity", "--output", self.output, stdin=data, no_site=True)
        projected = [{"severity": "warning"}, {"severity": "page"}, {"severity": "page"}, {}]
        self.assertEqual(json.loads(self.output.read_bytes())["alerts"], [{"labels": row} for row in projected])

    @unittest.skipUnless(HAS_ENGINE, "needs amtool and PyYAML")
    def test_native_amtool_query_pipes_into_verified_capture(self):
        payload = (ROOT / "demo/payment-routing-alerts.api.json").read_bytes()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path.partition("?")[0] != "/api/v2/alerts":
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
            worker.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}"
                query = subprocess.run([AMTOOL, f"--alertmanager.url={url}", "--no-version-check",
                                        "alert", "query", "-o", "json"], capture_output=True, timeout=15,
                                       cwd=self.root, env={"HOME": str(self.root), "XDG_CONFIG_HOME": str(self.root),
                                                           "XDG_CONFIG_DIRS": str(self.root)})
            finally:
                server.shutdown()
                worker.join()
        self.assertEqual(query.returncode, 0, query.stderr)
        prepared = self.prepare("-", *API, "--verify-api-receivers", SINGLE, "--amtool", AMTOOL,
                                "--keep-label", "alertname", "--keep-label", "severity", stdin=query.stdout)
        expected = [{"labels": {"alertname": "PaymentErrorsHigh", "severity": level}} for level in ("page", "warning")]
        self.assertEqual(json.loads(prepared.stdout), {"version": "4", "alerts": expected})

    def test_explicit_input_formats_and_invalid_rows_do_not_publish_a_fixture(self):
        hook = json.dumps({"version": "4", "alerts": self.rows}).encode()
        for options, data in [
            ((), self.export.read_bytes()), (API, hook), (("--input-format", "unknown"), b"[]"),
            (API, b"[]"), (API, b'{"status":"success","data":{"alerts":[]}}'),
            (API, b'[{"labels":{}},null]'), (API, b'[{"labels":{}},{}]'),
            (API, b'[{"labels":{"nonstring":false}}]'), (API, b'[{"labels":{"":"empty key"}}]'),
            (API, b'[{"labels":{"x":"first","x":"second"}}]'), (API, b'[{"labels":{},"extra":NaN}]'),
            (API, b'[{"labels":{"x":"\xff"}}]'), (API, b"["),
            (("--verify-api-receivers", AUDIT), hook),
        ]:
            with self.subTest(options=options, data=data):
                error = self.prepare("-", *options, "--output", self.output, stdin=data, status=2, no_site=True)
                if not options:
                    self.assertIn(b"--input-format alertmanager-api", error.stderr)
                self.assertFalse(self.output.exists())

    def test_existing_files_survive_an_api_export(self):
        original = self.export.read_bytes()
        self.output.write_bytes(b"existing fixture")
        for path in (self.output, self.export):
            with self.subTest(path=path):
                self.prepare(self.export, *API, "--output", path, status=2, no_site=True)
                self.assertEqual(self.export.read_bytes(), original)
                self.assertEqual(self.output.read_bytes(), b"existing fixture")

    @unittest.skipUnless(HAS_ENGINE, "needs amtool and PyYAML")
    def test_baseline_compares_recorded_receiver_sets_for_every_original_row(self):
        options = (*API, "--verify-api-receivers", AUDIT, "--amtool", AMTOOL)
        projected = self.prepare(self.export, *options, "--keep-label", "severity", "--keep-label", "alertname")
        self.assertEqual(json.loads(projected.stdout)["alerts"][1], {"labels": {"alertname": "PaymentErrorsHigh",
                                                                               "severity": "page"}})
        # The repeated alert has identical labels and a different recorded destination.
        stale = [*self.rows, {**self.rows[1], "receivers": [{"name": "payments-audit"}]}]
        mismatch = self.prepare("-", *options, "--output", self.output, stdin=json.dumps(stale).encode(), status=1)
        for evidence in (b"alert 3", b"payments-audit", b"payments-oncall"):
            self.assertIn(evidence, mismatch.stderr)
        self.assertNotIn(b"demo-cluster", mismatch.stderr)
        self.assertFalse(self.output.exists())

    @unittest.skipUnless(HAS_ENGINE, "needs amtool and PyYAML")
    def test_invalid_or_missing_recorded_receiver_is_an_input_error_only_when_verifying_it(self):
        for fields in ({}, {"receivers": None}, {"receivers": []}, {"receivers": "payments-oncall"},
                       {"receivers": [{}]}, {"receivers": [{"name": ""}]}, {"receivers": [{"name": False}]}):
            with self.subTest(fields=fields):
                rows = [self.rows[0], {"labels": self.page, **fields}]
                data = json.dumps(rows).encode()
                self.prepare("-", *API, stdin=data, no_site=True)
                error = self.prepare("-", *API, "--verify-api-receivers", AUDIT, "--amtool", AMTOOL,
                                     "--output", self.output, stdin=data, status=2)
                self.assertIn(b"alert 2", error.stderr)
                self.assertFalse(self.output.exists())

    @unittest.skipUnless(HAS_ENGINE, "needs amtool and PyYAML")
    def test_invalid_baseline_errors_withhold_webhook_endpoints(self):
        broken = self.root / "invalid-baseline.yml"
        # A parser diagnostic normally includes the contents of the offending YAML line.
        broken.write_text("route: [https://example.invalid/private, }\n", encoding="utf-8")
        error = self.prepare(self.export, *API, "--verify-api-receivers", broken, "--amtool", AMTOOL,
                             "--output", self.output, status=2)
        self.assertIn(b"invalid-baseline.yml", error.stderr)
        self.assertFalse(self.output.exists())

    @unittest.skipUnless(HAS_ENGINE, "needs amtool and PyYAML")
    def test_projection_must_preserve_routes_under_baseline_and_optional_candidate(self):
        projected = ("--keep-label", "severity", "--keep-label", "alertname")
        self.rows[1]["receivers"] = [{"name": "payments-oncall"}]
        raw = json.dumps(self.rows).encode()
        for baseline, extra_configs in ((OVERLAP, ()), (SINGLE, ("--verify-config", OVERLAP))):
            with self.subTest(baseline=baseline):
                options = (*API, "--verify-api-receivers", baseline, *extra_configs, "--amtool", AMTOOL)
                self.prepare("-", *options, *projected, stdin=raw)
                mismatch = self.prepare("-", *options, *projected, "--verify-match-counts", "--output", self.output,
                                        stdin=raw, status=1)
                self.assertIn(b"alert 2", mismatch.stderr)
                self.assertIn(b"payments-oncall", mismatch.stderr)
                self.assertNotIn(b"demo-cluster", mismatch.stderr)
                self.assertFalse(self.output.exists())
                self.prepare("-", *options, *projected, "--keep-label", "cluster", "--verify-match-counts", stdin=raw)
        # Ordinary set verification on the baseline still checks the projection without --verify-match-counts.
        self.prepare("-", *API, "--verify-api-receivers", SINGLE, "--amtool", AMTOOL, "--keep-label", "alertname",
                     "--output", self.output, stdin=raw, status=1)
        self.assertFalse(self.output.exists())
