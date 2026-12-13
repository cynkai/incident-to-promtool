import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demo"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))
SUBDIR = Path("on call") / "local inputs"
ARCHIVES = ("captures/second incident.zip", "captures/on-call's $ledger.zip")
POLICY = "captures/sample policy.json"
FIXTURE = "captures/historical.test.yml"
SUMMARY = "captures/historical.capture.json"
RULES = "payment rules.yml"
PROPOSED = "proposed rules.yml"
LOCAL_FIXTURE = "generated fixture.yml"
LOCAL_SUMMARY = "generated capture.json"


def git(repo, *args):
    return subprocess.check_output([
        "git", "-C", repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={os.devnull}", *args,
    ], text=True, stderr=subprocess.PIPE, timeout=30).strip()


@unittest.skipUnless(PROMTOOL and shutil.which("git"), "Git and promtool are required for local replay")
class ActionLocalReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.workspace = Path(temp.name)
        cls.repo = cls.workspace / "CI checkout"
        cls.clone = cls.workspace / "developer clone"
        (cls.repo / "captures").mkdir(parents=True)
        subprocess.run([
            sys.executable, ROOT / "incident_to_promtool.py", "bundle", DEMO / "demo.json",
            "--matrix", DEMO / "incident.matrix.json", "--rule-file", DEMO / "before.rules.yml",
            "--output", cls.repo / ARCHIVES[0],
        ], check=True, capture_output=True, timeout=30)
        shutil.copyfile(cls.repo / ARCHIVES[0], cls.repo / ARCHIVES[1])
        with ZipFile(cls.repo / ARCHIVES[0]) as bundle:
            fixture = bundle.read("incident.test.yml")
            summary = bundle.read("capture.json")
        (cls.repo / FIXTURE).write_bytes(fixture)
        (cls.repo / SUMMARY).write_bytes(summary)
        git(cls.repo, "init", "-q")
        git(cls.repo, "add", "--", FIXTURE, SUMMARY)
        git(cls.repo, "commit", "-qm", "Save captured fixture")
        cls.fixture_commit = git(cls.repo, "rev-parse", "HEAD")

        policy = {"schema_version": 1, "checks": [
            {"source": ARCHIVES[1], "max_gap": "30s"}, {"source": ARCHIVES[0], "max_gap": "29s"},
        ]}
        (cls.repo / POLICY).write_text(json.dumps(policy), encoding="utf-8")
        shutil.copyfile(DEMO / "before.rules.yml", cls.repo / RULES)
        git(cls.repo, "rm", "--", FIXTURE, SUMMARY)
        git(cls.repo, "add", "--", *ARCHIVES, POLICY, RULES)
        git(cls.repo, "commit", "-qm", "Save rule baseline and archive policy")
        cls.before = git(cls.repo, "rev-parse", "HEAD")

        for path in (RULES, PROPOSED):
            shutil.copyfile(DEMO / "after.rules.yml", cls.repo / path)
        git(cls.repo, "add", "--", RULES, PROPOSED)
        git(cls.repo, "commit", "-qm", "Fix payment alert")
        cls.after = git(cls.repo, "rev-parse", "HEAD")

        git(cls.workspace, "clone", "-q", "--no-local", str(cls.repo), str(cls.clone))
        git(cls.clone, "checkout", "-qb", "unrelated-work")
        git(cls.clone, "rm", "--", RULES, PROPOSED)
        git(cls.clone, "commit", "-qm", "Retire the payment rules after the reviewed change")
        for path in (*ARCHIVES, POLICY, RULES, PROPOSED, FIXTURE, SUMMARY):
            (cls.clone / path).write_bytes(b"uncommitted replacement\n")
        for repo in (cls.repo, cls.clone):
            (repo / SUBDIR).mkdir(parents=True)
            (repo / SUBDIR / LOCAL_FIXTURE).write_bytes(fixture)
            (repo / SUBDIR / LOCAL_SUMMARY).write_bytes(summary)

        cls.bin_dir = cls.workspace / "installed tools"
        cls.bin_dir.mkdir()
        (cls.bin_dir / "promtool").symlink_to(Path(PROMTOOL).resolve())
        shim = cls.bin_dir / "incident-to-promtool"
        shim.write_text(
            f"#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(ROOT / 'incident_to_promtool.py'))} \"$@\"\n",
            encoding="utf-8",
        )
        shim.chmod(0o755)

    def run_action(self, status, **inputs):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        runner = Path(temp.name)
        output, summary = runner / "outputs", runner / "summary"
        env = {key: value for key, value in os.environ.items() if not key.startswith("INCIDENT_")}
        env.update(
            RUNNER_TEMP=str(runner), GITHUB_WORKSPACE=str(self.workspace), GITHUB_OUTPUT=str(output),
            GITHUB_STEP_SUMMARY=str(summary), INCIDENT_ACTION_PATH=str(ROOT),
            INCIDENT_REPO_PATH=str(self.repo.relative_to(self.workspace) / SUBDIR), INCIDENT_RULE_FORMAT="prometheus",
            INCIDENT_PROMTOOL_PATH=PROMTOOL, INCIDENT_BEFORE_REF="HEAD^", INCIDENT_AFTER_REF="HEAD",
            **inputs,
        )
        original = subprocess.run(["bash", ROOT / "scripts/replay-action.sh"], env=env,
                                  text=True, capture_output=True, timeout=30)
        self.assertEqual(original.returncode, status, original.stdout + original.stderr)
        values = dict(line.split("=", 1) for line in output.read_text().splitlines()) if output.exists() else {}
        archive_requested = inputs.get("INCIDENT_ARCHIVE_WORKING_INPUTS", "false").strip().lower() == "true"
        if status == 2 or not archive_requested:
            self.assertNotIn("fixture-inputs-archive-path", values)
            self.assertEqual(list(runner.rglob("*.zip")), [])
        if status == 2:
            self.assertNotIn("replay-script-path", values)
            self.assertEqual(list(runner.rglob("*.sh")), [])
            return original.stderr
        script = Path(values["replay-script-path"])
        content = script.read_text(encoding="utf-8")
        for commit in (self.before, self.after):
            self.assertIn(commit, content)
        for runner_path in (str(self.repo), str(runner), str(PROMTOOL)):
            self.assertNotIn(runner_path, content)
        if status == 1:
            self.assertIn("Reproduce locally", Path(values["report-path"]).read_text(encoding="utf-8"))
            self.assertIn("Reproduce locally", summary.read_text(encoding="utf-8"))
        return values

    def rerun(self, values, status, cwd, *, inline=None, promtool=PROMTOOL):
        with tempfile.TemporaryDirectory() as directory:
            download = Path(directory)
            script = download / "downloaded replay.sh"
            shutil.copyfile(values["replay-script-path"], script)
            if archive := values.get("fixture-inputs-archive-path"):
                shutil.copyfile(archive, download / "working-inputs.zip")
            machine, junit = download / "local report.json", download / "local tests.xml"
            env = {key: value for key, value in os.environ.items()
                   if not key.startswith(("GITHUB_", "RUNNER_", "INCIDENT_"))}
            env["PATH"] = f"{self.bin_dir}{os.pathsep}{env['PATH']}"
            command = (["sh", "-c", inline] if inline is not None else
                       ["sh", script, f"--promtool={promtool}", "--json-report", machine, "--junit-report", junit])
            result = subprocess.run(command, cwd=cwd, env=env, text=True, capture_output=True, timeout=30)
            self.assertEqual(result.returncode, status, result.stdout + result.stderr)
            if status == 2:
                self.assertEqual(result.stdout, "")
                self.assertFalse(machine.exists())
                self.assertFalse(junit.exists())
                return result.stderr
            if inline is not None:
                return result.stdout
            self.assertEqual(machine.read_bytes(), Path(values["json-report-path"]).read_bytes())
            self.assertEqual(junit.read_bytes(), Path(values["junit-report-path"]).read_bytes())
            return json.loads(machine.read_bytes())

    def test_failed_scoped_bundle_comparison_replays_against_original_commits(self):
        values = self.run_action(
            1, INCIDENT_BUNDLES="\n".join(ARCHIVES), INCIDENT_BUNDLE_COVERAGE_POLICY=POLICY,
            INCIDENT_BEFORE_RULE_FILES=RULES, INCIDENT_AFTER_RULE_FILES=PROPOSED, INCIDENT_GATE="regressions",
            INCIDENT_TIMELINE_BUNDLE=ARCHIVES[1], INCIDENT_TIMELINE_ALERTNAME="PaymentErrorsHigh",
            INCIDENT_TIMELINE_MATCH_LABELS="severity=page",
            INCIDENT_TIMELINE_END="10m", INCIDENT_TIMELINE_FIRE_BY="7m", INCIDENT_TIMELINE_QUIET_THROUGH="5m30s",
        )
        report = self.rerun(values, 1, self.clone)
        self.assertEqual(report["commits"], {"before": self.before, "after": self.after})
        self.assertTrue(report["gate"]["passed"])
        self.assertEqual([bundle["path"] for bundle in report["bundles"]], list(ARCHIVES))
        self.assertFalse(report["bundle_coverage"]["passed"])
        self.assertEqual(report["timeline"]["bundle"]["path"], ARCHIVES[1])
        self.assertEqual(report["timeline"]["match_labels"], {"severity": "page"})
        self.assertTrue(report["timeline"]["deadline_gate"]["passed"])
        self.assertFalse(report["timeline"]["quiet_gate"]["passed"])

    def test_successful_pinned_fixture_replays_after_branch_moves(self):
        values = self.run_action(
            0, INCIDENT_FIXTURE=FIXTURE, INCIDENT_CAPTURE_SUMMARIES=SUMMARY, INCIDENT_FIXTURE_REF="HEAD~2",
            INCIDENT_RULE_FILES=RULES, INCIDENT_ARCHIVE_WORKING_INPUTS="false",
        )
        self.assertIn(self.fixture_commit, Path(values["replay-script-path"]).read_text(encoding="utf-8"))
        report = self.rerun(values, 0, self.clone)
        self.assertEqual(report["fixture_commit"], self.fixture_commit)
        self.assertEqual(report["summary"]["fixed"], 1)

    def test_local_fixture_and_summary_use_the_same_relative_paths_in_a_second_clone(self):
        values = self.run_action(
            0, INCIDENT_FIXTURE=LOCAL_FIXTURE, INCIDENT_CAPTURE_SUMMARIES=LOCAL_SUMMARY, INCIDENT_RULE_FILES=RULES,
        )
        report = self.rerun(values, 0, self.clone / SUBDIR)
        self.assertNotIn("fixture_commit", report)
        self.assertEqual(report["fixtures"][0]["capture_summary"], LOCAL_SUMMARY)
        self.assertEqual(report["summary"]["fixed"], 1)

    def test_changed_valid_timing_policy_cannot_turn_the_recorded_failure_into_a_pass(self):
        policy = "local timing policy.json"
        ci_policy = self.repo / SUBDIR / policy
        local_policy = self.clone / SUBDIR / policy
        passing_policy = (DEMO / "timing.policy.json").read_bytes()
        ci_policy.write_bytes(passing_policy)
        local_policy.write_bytes(passing_policy)
        inputs = dict(INCIDENT_FIXTURE=LOCAL_FIXTURE, INCIDENT_CAPTURE_SUMMARIES=LOCAL_SUMMARY,
                      INCIDENT_RULE_FILES=RULES, INCIDENT_TIMELINE_POLICY=policy)
        passing = self.run_action(0, **inputs)

        tighter_policy = json.loads(passing_policy)
        tighter_policy["checks"][0]["fire_by"] = "4m"
        ci_policy.write_text(json.dumps(tighter_policy), encoding="utf-8")
        failed = self.run_action(1, **inputs)
        self.assertEqual((passing["timeline-passed"], failed["timeline-passed"]), ("true", "false"))

        def recorded_digest(values):
            digest = json.loads(Path(values["json-report-path"]).read_bytes())["fixture_inputs_sha256"]
            self.assertRegex(digest, r"^[0-9a-f]{64}$")
            script = Path(values["replay-script-path"]).read_text(encoding="utf-8")
            self.assertIn(f"--fixture-inputs-sha256={digest}", script)
            return digest

        expected, actual = recorded_digest(failed), recorded_digest(passing)
        self.assertNotEqual(expected, actual)
        markdown = Path(failed["report-path"]).read_text(encoding="utf-8")
        reproduction = markdown.partition("### Reproduce locally")[2]
        inline = reproduction.partition("\n```sh\n")[2].partition("\n```")[0]
        self.assertIn(f"--fixture-inputs-sha256={expected}", inline)
        diagnostic = self.rerun(failed, 2, self.clone / SUBDIR)
        self.assertIn(f"expected {expected}", diagnostic.lower())
        self.assertIn(f"actual {actual}", diagnostic.lower())

        local_summary = self.clone / SUBDIR / LOCAL_SUMMARY
        ci_summary = self.repo / SUBDIR / LOCAL_SUMMARY
        self.addCleanup(shutil.copyfile, ci_summary, local_summary)
        local_summary.unlink()
        expected_summary = hashlib.sha256(ci_summary.read_bytes()).hexdigest()
        expected_policy = hashlib.sha256(ci_policy.read_bytes()).hexdigest()
        actual_policy = hashlib.sha256(local_policy.read_bytes()).hexdigest()
        for command in (None, inline):
            with self.subTest(inline=command is not None):
                diagnostic = self.rerun(failed, 2, self.clone / SUBDIR, inline=command)
                summary_error, = [line for line in diagnostic.splitlines() if LOCAL_SUMMARY in line]
                policy_error, = [line for line in diagnostic.splitlines() if policy in line]
                self.assertIn("missing capture summary", summary_error)
                self.assertIn(f"expected {expected_summary}, actual unavailable", summary_error)
                self.assertIn("changed timeline policy", policy_error)
                self.assertIn(f"expected {expected_policy}, actual {actual_policy}", policy_error)
                self.assertNotIn(LOCAL_FIXTURE, diagnostic)

        shutil.copyfile(ci_summary, local_summary)
        shutil.copyfile(ci_policy, local_policy)
        report = self.rerun(failed, 1, self.clone / SUBDIR)
        self.assertTrue(report["gate"]["passed"])
        self.assertFalse(report["timeline_policy"]["passed"])
        self.assertEqual(self.rerun(failed, 1, self.clone / SUBDIR, inline=inline).strip(),
                         markdown.partition("### Reproduce locally")[0].strip())

    def test_input_error_does_not_publish_a_replay_script(self):
        self.run_action(2, INCIDENT_FIXTURE="not a captured fixture", INCIDENT_RULE_FILES=RULES, INCIDENT_FIXTURE_REF="HEAD")

    def test_archived_working_inputs_reproduce_scoped_policy_without_writing_into_checkout(self):
        ci = self.repo / SUBDIR
        paths = [LOCAL_FIXTURE, "팀's second fixture.yml"]
        summaries = [LOCAL_SUMMARY, "팀's second capture.json"]
        policy = "selected timing policy.json"
        second = ci / "second capture.zip"
        subprocess.run([
            sys.executable, ROOT / "incident_to_promtool.py", "bundle", DEMO / "timing.incident.json",
            "--matrix", DEMO / "incident.matrix.json", "--rule-file", DEMO / "before.rules.yml", "--output", second,
        ], check=True, capture_output=True, timeout=30)
        with ZipFile(second) as bundle:
            (ci / paths[1]).write_bytes(bundle.read("incident.test.yml"))
            (ci / summaries[1]).write_bytes(bundle.read("capture.json"))
        with tempfile.TemporaryDirectory(dir=self.clone) as directory:
            checkout = Path(directory)
            existing = {paths[0]: b"local fixture\n", summaries[1]: b"local capture summary\n", policy: b"{}\n"}
            for name, data in existing.items():
                (checkout / name).write_bytes(data)
            for deadline, status in (("7m", 0), ("4m", 1)):
                with self.subTest(deadline=deadline):
                    check = {"source": paths[1], "alertname": "PaymentErrorsHigh", "end": "10m", "fire_by": deadline}
                    (ci / policy).write_text(json.dumps({"schema_version": 1, "checks": [check]}), encoding="utf-8")
                    values = self.run_action(
                        status, INCIDENT_ARCHIVE_WORKING_INPUTS="true", INCIDENT_FIXTURES="\n".join(paths),
                        INCIDENT_CAPTURE_SUMMARIES="\n".join(summaries), INCIDENT_TIMELINE_POLICY=policy,
                        INCIDENT_RULE_FILES=RULES,
                    )
                    self.assertEqual(Path(values["fixture-inputs-archive-path"]).name, "working-inputs.zip")
                    report = self.rerun(values, status, checkout)
                    self.assertEqual([row["path"] for row in report["fixtures"]], paths)
                    self.assertEqual([row["capture_summary"] for row in report["fixtures"]], summaries)
                    self.assertEqual([row["before"]["matched"] for row in report["fixtures"]], [1, 2])
                    self.assertEqual(report["timeline_policy"]["path"], policy)
                    timing, = report["timeline_policy"]["checks"]
                    self.assertEqual(timing["fixture_path"], paths[1])
                    self.assertEqual(report["timeline_policy"]["passed"], status == 0)
                    self.assertEqual({p.name: p.read_bytes() for p in checkout.iterdir()}, existing)

    def test_damaged_or_missing_input_archive_stops_before_promtool(self):
        values = self.run_action(
            0, INCIDENT_ARCHIVE_WORKING_INPUTS="true", INCIDENT_FIXTURE=LOCAL_FIXTURE,
            INCIDENT_CAPTURE_SUMMARIES=LOCAL_SUMMARY, INCIDENT_RULE_FILES=RULES,
        )
        original = Path(values["fixture-inputs-archive-path"])
        fixture = (self.repo / SUBDIR / LOCAL_FIXTURE).read_bytes()
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            damaged = work / "altered.zip"
            with ZipFile(original) as source, ZipFile(damaged, "w") as destination:
                altered = False
                for member in source.infolist():
                    data = source.read(member)
                    if data == fixture:
                        data += b"\n"
                        altered = True
                    destination.writestr(member, data)
                self.assertTrue(altered, "expected to find the captured fixture bytes in the archive")
            marker = work / "promtool-started"
            executable = work / "promtool"
            executable.write_text(f"#!/bin/sh\ntouch {shlex.quote(str(marker))}\nexit 1\n", encoding="utf-8")
            executable.chmod(0o755)
            for archive in (None, damaged):
                with self.subTest(archive=archive):
                    download = dict(values)
                    download["fixture-inputs-archive-path"] = archive
                    diagnostic = self.rerun(download, 2, self.clone / SUBDIR, promtool=executable)
                    self.assertRegex(diagnostic.lower(), r"(working-inputs|archive|sha-?256|digest|zip)")
                    self.assertFalse(marker.exists())

    def test_archive_working_inputs_rejects_invalid_or_inapplicable_inputs(self):
        for inputs in (
            {"INCIDENT_ARCHIVE_WORKING_INPUTS": "sometimes", "INCIDENT_FIXTURE": LOCAL_FIXTURE},
            {"INCIDENT_ARCHIVE_WORKING_INPUTS": "true", "INCIDENT_FIXTURE": FIXTURE, "INCIDENT_FIXTURE_REF": "HEAD~2"},
            {"INCIDENT_ARCHIVE_WORKING_INPUTS": "true", "INCIDENT_BUNDLE": ARCHIVES[0]},
        ):
            with self.subTest(inputs=inputs):
                diagnostic = self.run_action(2, INCIDENT_RULE_FILES=RULES, **inputs)
                self.assertIn("archive-working-inputs", diagnostic.lower())


if __name__ == "__main__":
    unittest.main()
