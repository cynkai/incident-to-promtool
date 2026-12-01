import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from urllib.parse import unquote


ROOT = Path(__file__).resolve().parents[1]
ACTION = ROOT / "compare-routing"
AMTOOL = shutil.which(os.environ.get("AMTOOL", "amtool"))
AFTER = "candidate 50%,: rollout.yml"
CAPTURE = "captures/payment.json"
RESOLVED = "resolved-webhook-loss"
TARGET = "webhook-target-removal"
URL = "https://example.invalid/private-notification-target"


@unittest.skipUnless(AMTOOL and importlib.util.find_spec("yaml"), "needs amtool and PyYAML")
class RoutingActionAnnotationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.workspace = self.root / "workspace"
        self.checkout = self.workspace / "nested checkout"
        self.work = self.checkout / "on call"
        (self.work / "captures").mkdir(parents=True)
        self.config("baseline.yml", resolved=True)
        self.config(AFTER, resolved=False)
        self.capture([("ordinary warning", "warning"), ("payment 50%\n::warning::untrusted", "page")])

    def config(self, path, *, resolved, warning_url=None):
        receivers = [{"name": "triage"}, {"name": "pager", "webhook_configs": [{"url": URL, "send_resolved": resolved}]}]
        if warning_url is not None:
            receivers[0]["webhook_configs"] = [{"url": warning_url}]
        route = {"receiver": "triage", "routes": [{"receiver": "pager", "matchers": ['severity="page"']}]}
        (self.work / path).write_text(json.dumps({"route": route, "receivers": receivers}), encoding="utf-8")

    def capture(self, alerts):
        rows = [{"labels": {"alertname": name, "severity": severity, "account": "private-tenant"}} for name, severity in alerts]
        (self.work / CAPTURE).write_text(json.dumps({"alerts": rows}), encoding="utf-8")

    def action(self, status, *, workspace=None, **inputs):
        work = tempfile.TemporaryDirectory(dir=self.root)
        self.addCleanup(work.cleanup)
        runner = Path(work.name)
        output = runner / "outputs"
        env = {k: v for k, v in os.environ.items() if not k.startswith("INCIDENT_")}
        env.update(PIP_NO_INDEX="1", RUNNER_TEMP=str(runner), GITHUB_OUTPUT=str(output), GITHUB_STEP_SUMMARY=str(runner / "summary"),
                   GITHUB_WORKSPACE=str(workspace or self.workspace), INCIDENT_AMTOOL=AMTOOL,
                   INCIDENT_BEFORE="baseline.yml", INCIDENT_AFTER=AFTER, INCIDENT_WEBHOOKS=CAPTURE, INCIDENT_FAIL_ON=RESOLVED,
                   PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"])
        env.update(inputs)
        proc = subprocess.run([sys.executable, "-I", ACTION / "run.py"], env=env, cwd=self.work,
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, status, proc.stdout + proc.stderr)
        lines = proc.stdout.splitlines()
        marker, = [line.removeprefix("::stop-commands::") for line in lines if line.startswith("::stop-commands::")]
        resume = lines.index(f"::{marker}::")
        annotations = []
        for i, line in enumerate(lines):
            if line.startswith("::error "):
                self.assertGreater(i, resume)
                header, message = line.removeprefix("::error ").split("::", 1)
                fields = dict(pair.split("=", 1) for pair in header.split(","))
                annotations.append(({k: unquote(v) for k, v in fields.items()}, unquote(message)))
        self.assertFalse(any(line.startswith("::warning") for line in lines[resume + 1:]))
        self.assertNotIn("private-notification-target", proc.stdout + proc.stderr)
        if status == 2:
            self.assertEqual(list(runner.iterdir()), [])
            return annotations, None, proc.stdout
        outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
        report = json.loads(Path(outputs["report-path"]).read_bytes())
        self.assertEqual(report["passed"], status == 0)
        return annotations, report, proc.stdout

    def test_default_annotation_encodes_candidate_path_and_contains_only_failed_alert_evidence(self):
        import yaml

        metadata = yaml.safe_load((ACTION / "action.yml").read_bytes())
        self.assertEqual(metadata["inputs"]["annotations"]["default"], "true")
        self.assertEqual(metadata["runs"]["steps"][0]["env"]["INCIDENT_ANNOTATIONS"], "${{ inputs.annotations }}")
        findings, report, raw = self.action(1, INCIDENT_REPO=str(self.root))
        (properties, message), = findings
        self.assertEqual(properties["file"], "nested checkout/on call/" + AFTER)
        self.assertNotIn("line", properties)
        self.assertIn("%25%2C%3A", raw)
        self.assertIn("payment 50%25%0A::warning::untrusted", raw)
        for detail in (CAPTURE, "alert 2", "pager", RESOLVED):
            self.assertIn(detail, message)
        self.assertNotIn("private-tenant", message)
        self.assertNotIn("ordinary warning", message)
        self.assertEqual(report["summary"]["resolved_webhook_failures"], 1)

    def test_opt_out_pass_and_input_errors_emit_no_annotations(self):
        for inputs, status in (({"INCIDENT_ANNOTATIONS": "false"}, 1), ({"INCIDENT_AFTER": "baseline.yml"}, 0),
                               ({"INCIDENT_ANNOTATIONS": "yes"}, 2), ({"INCIDENT_WEBHOOKS": "missing.json"}, 2)):
            with self.subTest(inputs=inputs):
                findings, report, _ = self.action(status, **inputs)
                self.assertEqual(findings, [])
                if status != 2:
                    self.assertEqual(report["summary"]["alerts"], 2)

    def test_bounded_annotations_represent_each_failed_gate_and_keep_every_alert_in_json(self):
        self.capture([("PaymentPage", "page")] * 12 + [("RareWarning", "warning")])
        self.config("baseline.yml", resolved=True, warning_url=URL + "/old")
        self.config(AFTER, resolved=False, warning_url=URL + "/replacement")
        findings, report, log = self.action(1, INCIDENT_FAIL_ON=RESOLVED + "\n" + TARGET)
        self.assertEqual(len(findings), 10)
        rare, = [msg for _, msg in findings if "alert 13" in msg]
        self.assertIn(RESOLVED, rare)
        self.assertIn(TARGET, rare)
        self.assertRegex(log, r"(?im)^(?!::).*\b3\b.*(?:report|annotation)")
        self.assertEqual(report["summary"]["failed_alerts"], 13)
        self.assertEqual(len(report["webhooks"][0]["alerts"]), 13)

    @unittest.skipUnless(shutil.which("git"), "needs Git")
    def test_pinned_revisions_link_only_the_matching_candidate_in_the_workspace(self):
        def git(*args):
            return subprocess.check_output(["git", "-C", self.checkout, "-c", "user.name=Test",
                                            "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false",
                                            "-c", f"core.hooksPath={os.devnull}", *args], text=True).strip()

        head_path = self.work / AFTER
        head_bytes = head_path.read_bytes()
        head_path.write_bytes((self.work / "baseline.yml").read_bytes())
        git("init", "--quiet")
        git("add", "--", ".")
        git("commit", "-qm", "baseline receiver and captures")
        base = git("rev-parse", "HEAD")
        head_path.write_bytes(head_bytes)
        self.capture([("second revision", "page")])
        git("commit", "-qam", "turn off recovery notifications and update the capture")
        head = git("rev-parse", "HEAD")
        path = "on call/" + AFTER
        # The Action is launched below the repository root; pinned paths start at the Git root.
        options = dict(INCIDENT_REPO=str(self.work), INCIDENT_BEFORE=path, INCIDENT_AFTER=path,
                       INCIDENT_BEFORE_REF=base, INCIDENT_AFTER_REF=head, INCIDENT_WEBHOOKS="",
                       INCIDENT_WEBHOOK_DIR="on call/captures", INCIDENT_WEBHOOK_REF=base, INCIDENT_INCLUDE_WEBHOOK_REF=head)
        expected_file = "nested checkout/" + path
        findings, report, _ = self.action(1, **options)
        self.assertEqual([props.get("file") for props, _ in findings], [expected_file, expected_file])
        self.assertEqual([hook["commit"] for hook in report["webhooks"]], [base, head])
        for (_, message), commit in zip(findings, (base, head)):
            self.assertIn("on call/" + CAPTURE, message)
            self.assertIn(commit[:12], message)

        def expect_unlinked(workspace=None):
            findings, report, _ = self.action(1, workspace=workspace, **options)
            self.assertEqual(len(findings), 2)
            self.assertEqual(report["after"]["commit"], head)
            for properties, message in findings:
                self.assertNotIn("file", properties)
                self.assertIn(path, message)
                self.assertIn(head[:12], message)

        alternate = self.root / "external workspace"
        alternate.mkdir()
        expect_unlinked(alternate)
        head_path.write_text("# local edits refer to different content\n", encoding="utf-8")
        expect_unlinked()
        head_path.unlink()
        expect_unlinked()

        if os.name == "posix":
            target = self.checkout / "same bytes elsewhere"
            target.write_bytes(head_bytes)
            head_path.symlink_to(target)
            expect_unlinked()

            head_path.unlink()
            os.mkfifo(head_path)
            expect_unlinked()

            head_path.unlink()
            head_path.write_bytes(head_bytes)
            moved = self.checkout / "moved directory"
            self.work.rename(moved)
            self.work.symlink_to(moved, target_is_directory=True)
            expect_unlinked()
