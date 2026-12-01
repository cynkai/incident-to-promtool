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


ROOT = Path(__file__).resolve().parents[1]
AMTOOL = shutil.which(os.environ.get("AMTOOL", "amtool"))


@unittest.skipUnless(AMTOOL and importlib.util.find_spec("yaml"), "needs amtool and PyYAML")
class RoutingWebhookDirectoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cwd = Path(temp.name)
        self.repo = self.cwd / "comparison repo"
        self.repo.mkdir()
        self.captures = self.cwd / "past incidents"
        self.captures.mkdir()

    def webhook(self, path, severity):
        path.parent.mkdir(parents=True, exist_ok=True)
        content = json.dumps({"alerts": [{"labels": {"alertname": "PaymentErrorsHigh", "severity": severity}}]}).encode()
        path.write_bytes(content)
        return hashlib.sha256(content).hexdigest()

    def compare(self, *args, status=0):
        proc = subprocess.run([
            sys.executable, ROOT / "incident_to_promtool.py", "compare-routing", "--format=json", "--amtool", AMTOOL,
            "--before", ROOT / "demo/payment-routing.yml", "--after", ROOT / "demo/payment-routing-audit.yml",
            "--repo", self.repo, *args,
        ], cwd=self.cwd, capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, status, proc.stderr or proc.stdout)
        if status == 2:
            self.assertEqual(proc.stdout, "")
            self.assertTrue(proc.stderr.strip())
            return proc.stderr
        return json.loads(proc.stdout)

    def git(self, *args):
        return subprocess.check_output([
            "git", "-c", "user.name=Test", "-c", "user.email=test@example.com",
            "-c", "commit.gpgsign=false", *args,
        ], cwd=self.repo, text=True).strip()

    def test_working_directory_matches_explicit_sorted_captures(self):
        files = {}
        for name, severity in (("z.json", "warning"), ("a/page,서울.jSoN", "page"), ("-2025 case.JSON", "warning"),
                               ("a! live.json", "warning")):
            path = self.captures / name
            files[path.relative_to(self.cwd).as_posix()] = self.webhook(path, severity)
        for extra in ("README.md", "z.json.bak", ".git/ignored.json"):
            path = self.captures / extra
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"not webhook JSON")

        paths = sorted(files, key=os.fsencode)
        report = self.compare("--webhook-dir", self.captures.name, status=1)
        self.assertEqual(report.pop("webhook_directory"), {"path": self.captures.name, "files": 4})
        self.assertEqual(report, self.compare(*paths, status=1))
        self.assertEqual([(w["path"], w["sha256"]) for w in report["webhooks"]], [(p, files[p]) for p in paths])
        self.assertEqual(report["summary"], {"alerts": 4, "changed": 1, "removed_from": 0})

    @unittest.skipUnless(os.name == "posix", "checks POSIX links and FIFOs")
    def test_discovery_skips_links_and_special_entries_and_rejects_a_link_as_its_root(self):
        outside = self.cwd / "outside"
        outside.mkdir()
        (outside / "bad.json").write_text("not JSON")
        self.webhook(self.captures / "keep.json", "warning")
        (self.captures / "linked.json").symlink_to(outside / "bad.json")
        (self.captures / "linked folder").symlink_to(outside, target_is_directory=True)
        (self.captures / "loop").symlink_to(self.captures, target_is_directory=True)
        os.mkfifo(self.captures / "pipe.json")
        report = self.compare("--webhook-dir", self.captures.name)
        self.assertEqual([w["path"] for w in report["webhooks"]], ["past incidents/keep.json"])
        (self.cwd / "alias").symlink_to(self.captures, target_is_directory=True)
        self.compare("--webhook-dir", "alias", status=2)

    @unittest.skipUnless(os.name == "posix" and os.geteuid() != 0, "checks POSIX directory permissions")
    def test_unreadable_subdirectory_fails_the_entire_comparison(self):
        self.webhook(self.captures / "warning.json", "warning")
        restricted = self.captures / "oncall"
        self.webhook(restricted / "page.json", "page")
        restricted.chmod(0)
        try:
            self.assertIn("oncall", self.compare("--webhook-dir", self.captures.name, status=2))
        finally:
            restricted.chmod(0o700)

    def test_ambiguous_missing_empty_and_malformed_inputs_produce_no_partial_verdict(self):
        self.compare(status=2)
        self.compare("--webhook-dir", self.captures.name, status=2)
        self.compare("--webhook-dir", "missing", status=2)
        capture = self.captures / "first.json"
        self.webhook(capture, "page")
        self.compare("--webhook-dir", self.captures.name, capture, status=2)
        self.compare("--webhook-dir", capture, status=2)
        (self.captures / "zzz bad.json").write_text('{"alerts":[]}')
        self.assertIn("zzz bad.json", self.compare("--webhook-dir", self.captures.name, status=2))

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_git_directory_pins_membership_and_bytes_to_the_requested_revision(self):
        self.git("init", "--quiet")
        folder = "captured events"
        page, warning = folder + "/-historic page.JSON", folder + "/payments/two.json"
        hashes = {page: self.webhook(self.repo / page, "page"), warning: self.webhook(self.repo / warning, "warning")}
        self.webhook(self.repo / "other.json", "warning")
        (self.repo / "empty").mkdir()
        (self.repo / "empty/keep").touch()
        if os.name == "posix":
            (self.repo / folder / "symlink.json").symlink_to("../other.json")
        self.git("add", "--all")
        self.git("commit", "-qm", "Original nested captures")
        base = self.git("rev-parse", "HEAD")
        (self.repo / page).unlink()
        self.webhook(self.repo / warning, "page")
        self.webhook(self.repo / folder / "new.json", "page")
        self.git("add", "--all")
        self.git("commit", "-qm", "Replace the prior incidents")
        shutil.rmtree(self.repo / folder)
        self.webhook(self.cwd / folder / "only in the caller.json", "warning")

        report = self.compare("--webhook-dir", folder, "--webhook-ref", "HEAD^", status=1)
        self.assertEqual(report["webhook_directory"], {"path": folder, "files": 2, "commit": base})
        self.assertEqual([(w["path"], w["sha256"], w["commit"]) for w in report["webhooks"]],
                         [(path, hashes[path], base) for path in (page, warning)])
        self.assertEqual(report["summary"], {"alerts": 2, "changed": 1, "removed_from": 0})
        root_report = self.compare("--webhook-dir", ".", "--webhook-ref", "HEAD^", "--fail-on", "removal")
        self.assertEqual([w["path"] for w in root_report["webhooks"]], [page, warning, "other.json"])
        for path in ("missing", "empty", page, "../" + folder):
            with self.subTest(path=path):
                self.compare("--webhook-dir", path, "--webhook-ref", base, status=2)
