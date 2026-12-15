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
CLI = ROOT / "incident_to_promtool.py"
DEMO = ROOT / "demo" / "churn"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))


class RedactBundleFailureTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)
        self.source = self.work / "input.zip"
        self.output = self.work / "share.zip"

    def bundle(self, selector="queue", **context):
        config = json.loads((DEMO / "demo.json").read_bytes())
        config["external_labels"] = {"empty_tenant": ""}
        config.update(context)
        path = self.work / "incident.json"
        path.write_text(json.dumps(config), encoding="utf-8")
        rule = self.work / "rules.yml"
        original = (DEMO / "before.rules.yml").read_text(encoding="utf-8")
        rule.write_text(original.replace("queue[2m]", selector + "[2m]"), encoding="utf-8")
        subprocess.run([sys.executable, CLI, "bundle", path, "--matrix", DEMO / "incident.matrix.json",
                        "--rule-file", rule, "--output", self.source], capture_output=True, check=True, timeout=30)

    def reject(self, *args, status):
        before = set(self.work.iterdir())
        source = self.source.read_bytes()
        result = subprocess.run([sys.executable, "-E", "-S", CLI, "redact-bundle", self.source, *args],
                                cwd=self.work, text=True, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        self.assertTrue(result.stderr)
        for private in ("worker-", "checkout", "private-rule-text", "Traceback"):
            self.assertNotIn(private, result.stdout + result.stderr)
        self.assertEqual(self.source.read_bytes(), source)
        self.assertEqual(set(self.work.iterdir()), before)
        return result.stderr

    def test_requires_a_single_mode_and_destination(self):
        self.bundle()
        for args in ((), ("--label", "pod"), ("--output", self.output),
                     ("--label", "__name__", "--output", self.output),
                     ("--label", "alertname", "--output", self.output),
                     ("--label", "pod", "--label", "pod", "--output", self.output),
                     ("--list-labels", "--label", "pod", "--output", self.output),
                     ("--list-labels", "--output", self.output)):
            with self.subTest(args=args):
                self.reject(*args, status=2)

    def test_invalid_capture_stops_before_promtool_even_if_manifest_is_updated(self):
        self.bundle()
        with ZipFile(self.source) as archive:
            original = {name: archive.read(name) for name in archive.namelist()}
        tool = self.work / "promtool"
        marker = self.work / "started"
        tool.write_text(f"#!{sys.executable}\nfrom pathlib import Path\nPath({str(marker)!r}).touch()\n",
                        encoding="utf-8")
        tool.chmod(0o700)
        for member, rehash in (("coverage.json", False), ("incident.matrix.json", False),
                               ("rules/rules-1.yml", False), ("incident.matrix.json", True), ("incident.json", True)):
            with self.subTest(member=member, rehash=rehash):
                files = original.copy()
                if not rehash:
                    files[member] += b"\n"
                elif member == "incident.matrix.json":
                    # A tiny input change leaves the four alerts unchanged but disagrees with the native test.
                    matrix = json.loads(files[member])
                    matrix["data"]["result"][0]["values"][0][1] = "91"
                    files[member] = json.dumps(matrix).encode()
                else:
                    # Even with valid hashes, a bundle may not import a local webhook.
                    config = json.loads(files[member])
                    check = config["expectations"][1]
                    labels = dict(check.pop("alerts")[0]["labels"], alertname=check["alertname"])
                    webhook = self.work / "private-rule-text.json"
                    webhook.write_text(json.dumps({"version": "4", "alerts": [{"status": "firing", "labels": labels}]}),
                                       encoding="utf-8")
                    check["alertmanager_webhook"] = str(webhook)
                    files[member] = json.dumps(config).encode()
                if rehash:
                    manifest = json.loads(files["manifest.json"])
                    manifest["files"][member] = hashlib.sha256(files[member]).hexdigest()
                    files["manifest.json"] = json.dumps(manifest).encode()
                with ZipFile(self.source, "w") as archive:
                    for name, data in files.items():
                        archive.writestr(name, data)
                self.reject("--list-labels", "--format", "json", status=2)
                self.reject("--label", "pod", "--output", self.output, "--promtool", tool, status=2)
                self.assertFalse(marker.exists())

    def test_native_tool_errors_do_not_disclose_diagnostics(self):
        self.bundle()
        tool = self.work / "failing tool"
        args = ["--label", "pod", "--output", self.output, "--promtool", tool, "--format", "json"]
        self.reject(*args, status=2)
        tool.write_text(f"#!{sys.executable}\nimport sys\nprint('worker-1')\n"
                        "sys.exit('private-rule-text')\n", encoding="utf-8")
        tool.chmod(0o700)
        self.reject(*args, status=2)

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_unmatched_or_empty_selection_never_partially_redacts(self):
        self.bundle()
        for label in ("unknown", "empty_tenant"):
            with self.subTest(label=label):
                self.reject("--label", "pod", "--label", label, "--output", self.output,
                            "--promtool", PROMTOOL, status=1)

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_existing_output_and_dangling_symlink_are_preserved(self):
        self.bundle()
        args = ["--label", "pod", "--promtool", PROMTOOL, "--output"]
        self.reject(*args, self.source, status=1)
        self.output.write_bytes(b"existing archive")
        self.reject(*args, self.output, status=1)
        self.assertEqual(self.output.read_bytes(), b"existing archive")
        self.output.unlink()
        self.output.symlink_to(self.work / "missing")
        self.reject(*args, self.output, status=1)
        self.assertTrue(self.output.is_symlink())
        self.assertFalse(self.output.exists())

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_literal_in_rule_is_rejected_even_when_it_does_not_change_the_alerts(self):
        # The selected worker never wins a checkpoint but its name would survive in the rule.
        self.bundle('queue{pod!="worker-3"}')
        self.reject("--label", "pod", "--output", self.output, "--promtool", PROMTOOL, status=1)

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_external_context_cannot_keep_a_selected_value(self):
        for context in ({"external_url": "https://ops.invalid/worker-2/overview"},
                        {"external_labels": {"instance": "worker-1"}}):
            with self.subTest(context=context):
                self.bundle(**context)
                self.reject("--label", "pod", "--output", self.output, "--promtool", PROMTOOL, status=1)
                self.source.unlink()

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_original_mismatch_cannot_be_hidden_by_changing_the_identifiers(self):
        self.bundle('queue{pod!~"worker-.+"}')
        error = self.reject("--label", "pod", "--output", self.output, "--promtool", PROMTOOL, status=1)
        self.assertIn("original", error)
        self.assertIn("2/4", error)

    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_changing_a_regex_match_after_redaction_prevents_publication(self):
        self.bundle('queue{pod=~"worker-.+"}')
        error = self.reject("--label", "pod", "--output", self.output, "--promtool", PROMTOOL, status=1)
        self.assertIn("masked", error)
        self.assertIn("2/4", error)
