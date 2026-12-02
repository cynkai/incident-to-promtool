import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "incident_to_promtool.py"
AUDIT = ROOT / "demo/payment-routing-audit.yml"
OVERLAP = ROOT / "demo/payment-routing-overlap.yml"
STOP = ROOT / "demo/payment-routing-stop.yml"
AMTOOL = shutil.which(os.environ.get("AMTOOL", "amtool"))
HAS_ENGINE = AMTOOL and importlib.util.find_spec("yaml")
CHECK = "--verify-webhook-receiver"


class RecordedWebhookReceiverTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.output = self.root / "capture.json"
        self.raw = json.loads((ROOT / "demo/alertmanager.webhook.json").read_bytes())
        self.raw["receiver"] = "payments-oncall"
        self.raw["alerts"][0]["labels"]["tenant"] = "private-tenant-922"
        self.raw["alerts"][0]["annotations"]["runbook"] = "https://example.invalid/private-runbook"
        self.raw["externalURL"] = "https://example.invalid/private-alertmanager"

    def prepare(self, data, *options, status=0, no_site=False):
        result = subprocess.run([sys.executable, *(["-S"] if no_site else []), CLI, "prepare-routing-capture", "-", *options],
                                cwd=self.root, input=json.dumps(data).encode(), capture_output=True, timeout=30)
        self.assertEqual(result.returncode, status, result.stderr)
        self.assertNotIn(b"private-runbook", result.stdout + result.stderr)
        self.assertNotIn(b"private-alertmanager", result.stdout + result.stderr)
        if status:
            self.assertFalse(result.stdout)
            self.assertTrue(result.stderr.strip())
            self.assertNotIn(b"private-tenant-922", result.stderr)
            self.assertFalse(self.output.exists())
        return result

    def config(self, name, fallback, routes=()):
        receivers = sorted({fallback, *(route["receiver"] for route in routes)})
        path = self.root / name
        path.write_text(json.dumps({"route": {"receiver": fallback, "routes": list(routes)},
                                    "receivers": [{"name": receiver} for receiver in receivers]}), encoding="utf-8")
        return path

    def test_missing_and_malformed_receiver_fail_only_when_requested(self):
        hook = {key: value for key, value in self.raw.items() if key != "receiver"}
        capture = self.prepare(hook, "--keep-label", "alertname", no_site=True).stdout
        self.assertEqual(json.loads(capture), {"version": "4", "alerts": [{"labels": {"alertname": "PaymentErrorsHigh"}}]})
        for source in [hook, json.loads(capture), *({**hook, "receiver": value} for value in (None, "", {}, 17, "x,y", "x\ny"))]:
            with self.subTest(receiver=source.get("receiver")):
                error = self.prepare(source, CHECK, AUDIT, "--output", self.output, status=2)
                self.assertIn(b"receiver", error.stderr)
                self.assertEqual(self.prepare(source, "--keep-label", "alertname", no_site=True).stdout, capture)

    def test_grafana_and_api_formats_reject_webhook_receiver_verification(self):
        for fmt, data in (("grafana-webhook", {**self.raw, "version": "1"}),
                          ("alertmanager-api", [{"labels": {}, "receivers": [{"name": "payments-oncall"}]}])):
            with self.subTest(fmt=fmt):
                error = self.prepare(data, "--input-format", fmt, CHECK, AUDIT, "--output", self.output,
                                     status=2, no_site=True)
                self.assertIn(CHECK.encode(), error.stderr)

    def test_noncanonical_receiver_wire_text_fails_without_echoing_the_recorded_value(self):
        for malformed in ("private.recorded", r"private\-recorded", "private-recorded\\", "private-recorded\ud800"):
            with self.subTest(wire=repr(malformed)):
                self.raw["receiver"] = malformed
                failure = self.prepare(self.raw, CHECK, AUDIT, "--output", self.output, status=2, no_site=True)
                self.assertIn(b"receiver", failure.stderr)
                self.assertNotIn(b"private", failure.stderr)

    @unittest.skipUnless(HAS_ENGINE, "needs amtool and PyYAML")
    def test_membership_with_continue_routes_preserves_other_matches_counts_and_user_pins(self):
        labels = self.raw["alerts"][0]["labels"]
        labels["team"] = "payments"
        self.raw["alerts"] *= 2
        # The audit config selects audit + on-call; overlap selects on-call twice.
        # STOP is a proposed config that only needs to preserve its own original routes.
        args = (CHECK, AUDIT, CHECK, OVERLAP, "--verify-config", STOP, "--amtool", AMTOOL)
        expected = {key: labels[key] for key in ("alertname", "cluster", "severity", "team")}
        data = self.prepare(self.raw, *args, "--minimize-labels", "--keep-label", "team").stdout
        self.assertEqual(json.loads(data), {"version": "4", "alerts": [{"labels": expected}] * 2})
        self.assertNotIn(b"private-tenant-922", data)

        kept = ("--keep-label", "alertname", "--keep-label", "severity")
        self.prepare(self.raw, *args, *kept)
        loss = self.prepare(self.raw, *args, *kept, "--verify-match-counts", "--output", self.output, status=1)
        self.assertIn(b"match counts", loss.stderr)
        self.assertIn(b"payments-oncall", loss.stderr)

        # A second observed baseline must also contain the recorded receiver.
        error = self.prepare(self.raw, CHECK, AUDIT, CHECK, STOP, "--amtool", AMTOOL,
                             "--output", self.output, status=1)
        self.assertIn(STOP.name.encode(), error.stderr)
        self.assertIn(b"alert 1", error.stderr)

    @unittest.skipUnless(HAS_ENGINE, "needs amtool and PyYAML")
    def test_each_original_alert_must_reach_recorded_receiver_before_projection(self):
        config = self.config("baseline.yml", "payments-oncall", [{"receiver": "triage", "matchers": ['lane="shadow"']}])
        self.raw["alerts"].append({"labels": {"alertname": "Second", "lane": "shadow", "tenant": "private-tenant-922"}})
        # After dropping lane both rows reach on-call. The original second row reached triage.
        result = self.prepare(self.raw, CHECK, config, "--keep-label", "alertname", "--amtool", AMTOOL,
                              "--output", self.output, status=1)
        self.assertIn(b"alert 2", result.stderr)
        self.assertIn(b"payments-oncall", result.stderr)
        self.assertIn(b"triage", result.stderr)
        self.assertNotIn(b"shadow", result.stderr)

    @unittest.skipUnless(HAS_ENGINE, "needs amtool and PyYAML")
    def test_receiver_wire_text_distinguishes_metacharacters_and_literal_backslashes(self):
        # Alertmanager template.Data.Receiver uses Go regexp.QuoteMeta on the receiver name.
        dotted = self.config("dotted.yml", "on.call")
        literal_slash = self.config("slash.yml", r"on\.call")
        options = ("--amtool", AMTOOL, "--keep-label", "alertname")
        self.raw["receiver"] = r"on\.call"
        self.prepare(self.raw, CHECK, dotted, *options)
        self.prepare(self.raw, CHECK, literal_slash, *options, "--output", self.output, status=1)
        self.raw["receiver"] = r"on\\\.call"
        self.prepare(self.raw, CHECK, literal_slash, *options)
        self.prepare(self.raw, CHECK, dotted, *options, "--output", self.output, status=1)

        config = self.config("quoted.yml", r"한글[.*]+(x)?|{prod}^$\path- #/<>&amp;'")
        self.raw["receiver"] = r"한글\[\.\*\]\+\(x\)\?\|\{prod\}\^\$\\path- #/<>&amp;'"
        self.prepare(self.raw, CHECK, config, *options)

    @unittest.skipUnless(HAS_ENGINE and os.name == "posix", "needs native amtool, PyYAML and a script executable")
    def test_duplicate_verification_paths_share_one_native_replay(self):
        log = self.root / "calls"
        wrapper = self.root / "amtool"
        wrapper.write_text(f"#!{sys.executable}\nimport os, sys\nfrom pathlib import Path\n"
                           f"with Path({str(log)!r}).open('a') as stream: stream.write('call\\n')\n"
                           f"os.execv({AMTOOL!r}, [{AMTOOL!r}, *sys.argv[1:]])\n", encoding="utf-8")
        wrapper.chmod(0o700)
        self.raw["alerts"] *= 3
        self.prepare(self.raw, "--verify-config", AUDIT, CHECK, AUDIT, CHECK, AUDIT, "--amtool", wrapper)
        self.assertEqual(log.read_text(encoding="utf-8").splitlines(), ["call"])

    @unittest.skipUnless(HAS_ENGINE and shutil.which("git"), "needs native amtool, PyYAML and Git")
    def test_committed_receiver_and_working_projection_use_their_own_config_bytes(self):
        repo = self.root / "deployment repo"
        relative = "config/alert routes.yml"
        deployed_file = repo / relative
        deployed_file.parent.mkdir(parents=True)

        def git(*args):
            return subprocess.check_output(
                ["git", "-C", repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={os.devnull}", *args],
                text=True,
            ).strip()

        git("init", "--quiet")
        deployed_file.write_bytes(AUDIT.read_bytes())
        git("add", "--", relative)
        git("commit", "--quiet", "-m", "Route payments to on-call")
        deployed = git("rev-parse", "HEAD")
        git("tag", "deployed", deployed)
        deployed_file.write_bytes(STOP.read_bytes())
        git("commit", "--quiet", "-am", "Stop after audit")
        wrong_commit = git("rev-parse", "HEAD")
        deployed_file.unlink()

        # The caller's current proposal is outside the selected Git repository.
        working_file = self.root / relative
        working_file.parent.mkdir()
        working_file.write_bytes(OVERLAP.read_bytes())
        at = "--verify-webhook-receiver-at"
        options = ("--repo", deployed_file.parent, "--amtool", AMTOOL, "--minimize-labels")
        pinned = self.prepare(self.raw, *options, at, "deployed", relative).stdout
        self.assertEqual(set(json.loads(pinned)["alerts"][0]["labels"]), {"alertname", "severity"})
        both = self.prepare(self.raw, *options, at, "deployed", relative, at, deployed, relative,
                            "--verify-config", relative).stdout
        self.assertEqual(set(json.loads(both)["alerts"][0]["labels"]), {"alertname", "severity", "cluster"})
        self.assertEqual(both, self.prepare(self.raw, *options, CHECK, AUDIT, "--verify-config", relative).stdout)
        mismatch = self.prepare(self.raw, *options, at, "deployed", relative, at, "HEAD", relative,
                                "--output", self.output, status=1)
        self.assertIn(wrong_commit.encode(), mismatch.stderr)
        self.assertIn(relative.encode(), mismatch.stderr)
        for ref, path in (("missing-ref", relative), ("deployed", "missing.yml"), ("deployed", "../routes.yml")):
            with self.subTest(ref=ref, path=path):
                self.prepare(self.raw, *options, at, ref, path, "--output", self.output, status=2)
        self.assertFalse(deployed_file.exists())
        self.assertEqual(working_file.read_bytes(), OVERLAP.read_bytes())


if __name__ == "__main__":
    unittest.main()
