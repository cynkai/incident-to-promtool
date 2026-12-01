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

    def commit(self, message):
        self.git("add", "--all")
        self.git("commit", "--quiet", "-m", message)
        return self.git("rev-parse", "HEAD")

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

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_include_revision_keeps_old_versions_and_replays_changed_and_new_paths_in_order(self):
        self.git("init", "--quiet")
        folder = "past incidents"
        added, deleted, edited, mode_only = [f"{folder}/{name}.json" for name in ("a", "b", "c", "z")]
        for path in (mode_only, edited, deleted):
            warning_hash = self.webhook(self.repo / path, "warning")
        base = self.commit("Save warning captures")
        (self.repo / deleted).unlink()
        page_hash = self.webhook(self.repo / edited, "page")
        self.webhook(self.repo / added, "page")
        self.git("add", "--all")
        self.git("update-index", "--chmod=+x", "--", mode_only)
        self.git("commit", "--quiet", "-m", "Edit one capture, remove one, add one, change file mode")
        head = self.git("rev-parse", "HEAD")
        self.assertNotEqual(self.git("ls-tree", base, "--", mode_only), self.git("ls-tree", head, "--", mode_only))
        shutil.rmtree(self.repo / folder)

        base_options = ["--webhook-dir", folder, "--webhook-ref", base]
        self.assertTrue(self.compare(*base_options)["passed"])
        junit = self.cwd / "replays.xml"
        result = self.compare(*base_options, "--include-webhook-ref", head, "--junit-report", junit, status=1)
        self.assertEqual(result["webhook_directory"],
                         {"path": folder, "commit": base, "include_commit": head, "files": 5, "included_files": 2})
        expected_sources = [(path, base, warning_hash) for path in (deleted, edited, mode_only)]
        expected_sources += [(path, head, page_hash) for path in (added, edited)]
        self.assertEqual([(w["path"], w["commit"], w["sha256"]) for w in result["webhooks"]], expected_sources)
        self.assertEqual([w["alerts"][0]["passed"] for w in result["webhooks"]], [True, True, True, False, False])
        self.assertEqual(result["summary"], {"alerts": 5, "changed": 2, "removed_from": 0})
        suites = ElementTree.parse(junit).findall("testsuite")
        sources = [{p.get("name"): p.get("value") for p in s.findall("properties/property")} for s in suites]
        self.assertEqual([(p["webhook.path"], p["webhook.commit"], p["webhook.sha256"]) for p in sources],
                         expected_sources)
        case_ids = [(c.get("classname"), c.get("name")) for s in suites for c in s.findall("testcase")]
        self.assertEqual(len(set(case_ids)), 5)

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_include_revision_accepts_a_directory_added_or_removed_and_requires_a_combined_capture(self):
        self.git("init", "--quiet")
        (self.repo / "README").touch()
        empty = self.commit("No captures yet")
        filename = "incidents/payment.json"
        digest = self.webhook(self.repo / filename, "page")
        with_page = self.commit("First captured page")
        for base, head, included in ((empty, with_page, 1), (with_page, empty, 0), (with_page, with_page, 0)):
            with self.subTest(base=base, head=head):
                report = self.compare("--webhook-dir", "incidents", "--webhook-ref", base,
                                      "--include-webhook-ref", head, status=1)
                self.assertEqual(report["webhook_directory"],
                                 {"path": "incidents", "commit": base, "include_commit": head,
                                  "files": 1, "included_files": included})
                capture, = report["webhooks"]
                self.assertEqual((capture["path"], capture["sha256"], capture["commit"]),
                                 (filename, digest, with_page))
        junit = self.cwd / "should not exist.xml"
        self.compare("--webhook-dir", "incidents", "--webhook-ref", empty, "--include-webhook-ref", empty,
                     "--junit-report", junit, status=2)
        self.assertFalse(junit.exists())

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_include_revision_fails_closed_on_malformed_inputs_or_an_incompatible_selection(self):
        self.git("init", "--quiet")
        folder = self.repo / "incidents"
        self.webhook(folder / "a.json", "page")
        base = self.commit("Valid page")
        (folder / "z.json").write_text('{"alerts":[]}')
        malformed = self.commit("Add an invalid webhook")
        shutil.rmtree(folder)
        folder.write_text("This is a regular file.")
        file_ref = self.commit("Replace the directory with a file")
        junit = self.cwd / "should not exist.xml"
        for args, hint in [
            (["--webhook-dir", "incidents", "--webhook-ref", base, "--include-webhook-ref", malformed], "z.json"),
            (["--webhook-dir", "incidents", "--webhook-ref", base, "--include-webhook-ref", file_ref], "incidents"),
            (["--webhook-dir", "incidents", "--webhook-ref", file_ref, "--include-webhook-ref", base], "incidents"),
            (["--webhook-dir", "incidents", "--include-webhook-ref", base], "webhook-ref"),
            (["incidents/a.json", "--webhook-ref", base, "--include-webhook-ref", base], "webhook-dir"),
        ]:
            with self.subTest(args=args):
                message = self.compare(*args, "--junit-report", junit, status=2)
                self.assertIn(hint, message)
                self.assertFalse(junit.exists())
