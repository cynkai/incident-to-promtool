import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from xml.etree import ElementTree


ROOT = Path(__file__).resolve().parents[1]
AMTOOL = shutil.which(os.environ.get("AMTOOL", "amtool"))
CONFIG = "alert routing.yml"
WEBHOOK = "incident alerts.json"


@unittest.skipUnless(AMTOOL and shutil.which("git") and importlib.util.find_spec("yaml"), "needs amtool, git and PyYAML")
class CompareGitRoutingTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.cwd = Path(scratch.name)
        self.repo = self.cwd / "config repo"
        self.repo.mkdir()
        self.git("init", "--quiet")
        self.original = (ROOT / "demo/payment-routing.yml").read_bytes()
        self.edited = (ROOT / "demo/payment-routing-audit.yml").read_bytes()
        self.page = (ROOT / "demo/alertmanager.webhook.json").read_bytes()
        (self.repo / CONFIG).write_bytes(self.original)
        (self.repo / WEBHOOK).write_bytes(self.page)
        self.git("add", "--", CONFIG, WEBHOOK)
        self.git("commit", "--quiet", "-m", "Save the original route and page")
        self.base = self.git("rev-parse", "HEAD")
        (self.repo / CONFIG).write_bytes(self.edited)
        warning = json.loads(self.page)
        warning["alerts"][0]["labels"]["severity"] = "warning"
        (self.repo / WEBHOOK).write_text(json.dumps(warning), encoding="utf-8")
        self.git("commit", "--quiet", "-am", "Add the audit receiver and update the capture")
        self.head = self.git("rev-parse", "HEAD")

    def git(self, *args):
        return subprocess.check_output([
            "git", "-c", "user.name=Test", "-c", "user.email=test@example.com",
            "-c", "commit.gpgsign=false", *args,
        ], cwd=self.repo, text=True).strip()

    def compare(self, *options, status=0, before=CONFIG):
        result = subprocess.run([
            sys.executable, ROOT / "incident_to_promtool.py", "compare-routing", WEBHOOK,
            "--repo", self.repo, "--before", before, "--after", CONFIG,
            "--amtool", AMTOOL, "--format", "json", *options,
        ], cwd=self.cwd, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, status, result.stderr or result.stdout)
        if status == 2:
            self.assertEqual(result.stdout, "")
            self.assertTrue(result.stderr.strip())
            return
        return json.loads(result.stdout)

    def test_commit_pinned_inputs_survive_worktree_edits(self):
        (self.repo / CONFIG).write_text("uncommitted text", encoding="utf-8")
        (self.repo / WEBHOOK).unlink()
        junit = self.cwd / "routing.xml"
        report = self.compare("--before-ref", "HEAD^", "--after-ref", "HEAD", "--webhook-ref", "HEAD^",
                              "--junit-report", junit, status=1)
        self.assertEqual(report["before"], {"path": CONFIG, "commit": self.base,
                                            "sha256": hashlib.sha256(self.original).hexdigest()})
        self.assertEqual(report["after"], {"path": CONFIG, "commit": self.head,
                                           "sha256": hashlib.sha256(self.edited).hexdigest()})
        capture, = report["webhooks"]
        self.assertEqual((capture["path"], capture["commit"], capture["sha256"]),
                         (WEBHOOK, self.base, hashlib.sha256(self.page).hexdigest()))
        props = {p.get("name"): p.get("value") for p in ElementTree.parse(junit).findall("testsuite/properties/property")}
        for role, source in (("before", report["before"]), ("after", report["after"]), ("webhook", capture)):
            for field in ("path", "sha256", "commit"):
                self.assertEqual(props[f"{role}.{field}"], source[field])
        self.assertEqual(capture["alerts"][0]["added_receivers"], ["payments-audit"])
        at_head = self.compare("--before-ref", "HEAD^", "--after-ref", "HEAD", "--webhook-ref", "HEAD")
        self.assertEqual(at_head["summary"], {"alerts": 1, "changed": 0, "removed_from": 0})
        self.assertEqual((self.repo / CONFIG).read_text(), "uncommitted text")
        self.assertFalse((self.repo / WEBHOOK).exists())

    def test_local_inputs_follow_invocation_directory_with_git_baseline(self):
        (self.cwd / CONFIG).write_bytes(self.original)
        (self.cwd / WEBHOOK).write_bytes(self.page)
        report = self.compare("--before-ref", "HEAD", "--fail-on", "removal", status=1)
        self.assertEqual(report["after"], {"path": CONFIG, "sha256": hashlib.sha256(self.original).hexdigest()})
        capture, = report["webhooks"]
        self.assertNotIn("commit", capture)
        self.assertEqual(capture["alerts"][0]["removed_receivers"], ["payments-audit"])

    def test_unavailable_committed_inputs_do_not_fall_back_to_local_files(self):
        (self.cwd / CONFIG).write_bytes(self.original)
        (self.cwd / WEBHOOK).write_bytes(self.page)
        for ref, path in (("no-such-ref", CONFIG), ("HEAD", "./" + CONFIG), ("HEAD", "../" + CONFIG),
                          ("HEAD", "missing.yml"), ("HEAD", str(self.cwd / CONFIG))):
            with self.subTest(ref=ref, path=path):
                self.compare("--before-ref", ref, before=path, status=2)
        self.compare("--webhook-ref", "no-such-ref", status=2)
