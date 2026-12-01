import hashlib
from html import unescape
import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from xml.etree import ElementTree


ROOT = Path(__file__).resolve().parents[1]
ACTION = ROOT / "compare-routing"
AMTOOL = shutil.which(os.environ.get("AMTOOL", "amtool"))
BASH = shutil.which("bash")


@unittest.skipUnless(BASH and importlib.util.find_spec("yaml"), "needs Bash and PyYAML")
class CompareRoutingActionTests(unittest.TestCase):
    def setUp(self):
        import yaml

        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.checkout = self.root / "consumer checkout"
        self.runner = self.root / "runner temp"
        self.checkout.mkdir()
        self.runner.mkdir()
        self.outputs = self.root / "step outputs"
        self.summary = self.root / "step summary"
        self.metadata = yaml.safe_load((ACTION / "action.yml").read_bytes())
        self.page = "--payment page.json"
        self.warning = "historical warning.json"
        self.before = "--baseline routes.yml"
        self.after = "routes with audit.yml"
        for name, sample in ((self.before, "payment-routing.yml"), (self.after, "payment-routing-audit.yml")):
            shutil.copyfile(ROOT / "demo" / sample, self.checkout / name)
        page = (ROOT / "demo/alertmanager.webhook.json").read_bytes()
        (self.checkout / self.page).write_bytes(page)
        warning = json.loads(page)
        warning["alerts"][0]["labels"]["severity"] = "warning"
        (self.checkout / self.warning).write_text(json.dumps(warning), encoding="utf-8")

    def run_action(self, inputs, expected_exit, *, output_destination=None, private_values=()):
        # Exercise the same env bindings and shell command as a consumer of the composite action.
        step, = self.metadata["runs"]["steps"]
        bindings = {"${{ github.action_path }}": str(ACTION)}
        for key, spec in self.metadata["inputs"].items():
            bindings["${{ inputs." + key + " }}"] = inputs.get(key, spec.get("default", ""))
        env = {**os.environ, **{key: bindings[value] for key, value in step["env"].items()},
               "RUNNER_TEMP": str(self.runner), "GITHUB_WORKSPACE": str(self.checkout),
               "GITHUB_STEP_SUMMARY": str(self.summary), "GITHUB_OUTPUT": str(output_destination or self.outputs),
               "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"],
               "PIP_NO_INDEX": "1", "PIP_CONFIG_FILE": os.devnull, "PIP_FIND_LINKS": ""}
        self.outputs.write_text("", encoding="utf-8")
        result = subprocess.run([BASH, "-eu", "-o", "pipefail", "-c", step["run"]], cwd=self.checkout,
                                env=env, capture_output=True, text=True, timeout=45)
        for value in private_values:
            self.assertNotIn(value, result.stdout + result.stderr)
        self.assertEqual(result.returncode, expected_exit, result.stderr or result.stdout)
        lines = iter(self.outputs.read_text().splitlines())
        outputs = {}
        for line in lines:
            name, marker, delimiter = line.partition("<<")
            if marker and "=" not in name:
                value = []
                for part in lines:
                    if part == delimiter:
                        break
                    value.append(part)
                else:
                    self.fail(f"unterminated output {name!r}")
                outputs[name] = "\n".join(value)
            else:
                name, value = line.split("=", 1)
                outputs[name] = value
        return outputs

    def inputs(self, **options):
        return {"before": self.before, "after": self.after, "amtool": AMTOOL or sys.executable,
                "webhooks": f"{self.page}\r\n\r\n{self.warning}\r\n", **options}

    @unittest.skipUnless(AMTOOL, "needs amtool")
    def test_both_gate_outcomes_keep_full_reports_and_forward_literal_multiline_paths(self):
        (self.checkout / "alertmanager_routing.py").write_text(
            "raise RuntimeError('loaded module from consumer checkout')\n", encoding="utf-8",
        )
        reports = set()
        for options, status, removed in (
            ({}, 1, 0),
            ({"fail-on": "removal"}, 0, 0),
            ({"before": self.after, "after": self.before, "fail-on": "removal"}, 1, 1),
        ):
            with self.subTest(options=options):
                self.summary.write_text("Earlier job summary\n", encoding="utf-8")
                outputs = self.run_action(self.inputs(**options), status)
                report_path = Path(outputs.pop("report-path"))
                self.assertEqual(report_path.parent, self.runner)
                self.assertNotIn(report_path, reports)
                reports.add(report_path)
                self.assertEqual(outputs, {"passed": str(status == 0).lower(), "alerts": "2",
                                           "changed": "1", "removed-from": str(removed)})
                report = json.loads(report_path.read_bytes())
                self.assertIs(report["passed"], status == 0)
                self.assertEqual(report["fail_on"], options.get("fail-on", "any-change"))
                first, second = report["webhooks"]
                self.assertEqual((first["path"], second["path"]), (self.page, self.warning))
                self.assertEqual(first["alerts"][0]["removed_receivers"], ["payments-audit"] if removed else [])
                self.assertEqual(second["alerts"][0]["after_receivers"], ["payments-triage"])
                summary = self.summary.read_text()
                self.assertTrue(summary.startswith("Earlier job summary\n"))
                self.assertIn("payments-audit", summary)
                self.assertIn("payments-triage", summary)
        self.assertEqual(set(self.runner.iterdir()), reports)
        step_id = self.metadata["runs"]["steps"][0]["id"]
        for name, output in self.metadata["outputs"].items():
            self.assertEqual(output["value"], "${{ steps." + step_id + ".outputs." + name + " }}")
        self.assertEqual(set(self.metadata["outputs"]),
                         {"passed", "alerts", "changed", "removed-from", "protected-losses", "integration-reductions",
                          "integration-failures", "duplicate-match-increases", "webhook-target-failures", "resolved-webhook-failures",
                          "failed-alerts", "report-path", "junit-path"})

    @unittest.skipUnless(AMTOOL, "needs amtool")
    def test_webhook_target_replacement_preserves_only_counts_in_logs_and_reports(self):
        sample = (ROOT / "demo/payment-routing-webhook.yml").read_text()
        old_url = "private-original-endpoint"
        new_file = "private-replacement-path"
        private = (old_url, new_file)
        before = self.checkout / "with original.yml"
        after = self.checkout / "edited.yml"
        original = sample.replace("https://example.invalid/payments-oncall", f"https://example.invalid/{old_url}")
        before.write_text(original)
        file_entry = f"      - url_file: /example/{new_file}\n"
        options = self.inputs(before=str(before), after=str(after), junit="true",
                              **{"fail-on": "webhook-target-removal"})
        for replace in (False, True):
            with self.subTest(replace=replace):
                contents = original[:original.index("      - url:")] if replace else original
                after.write_text(contents + file_entry)
                self.summary.write_text("")
                outputs = self.run_action(options, int(replace), private_values=private)
                report = Path(outputs.pop("report-path")).read_text()
                xml = Path(outputs.pop("junit-path")).read_text()
                self.assertEqual(outputs, {"passed": str(not replace).lower(), "alerts": "2", "changed": "0",
                                           "removed-from": "0", "webhook-target-failures": str(int(replace))})
                page, warning = [w["alerts"][0] for w in json.loads(report)["webhooks"]]
                expected = [{"receiver": "payments-oncall", "before": 1, "after": 1, "removed": 1}]
                self.assertEqual(page["webhook_target_losses"], expected if replace else [])
                self.assertEqual(warning["webhook_target_losses"], [])
                self.assertEqual(ElementTree.fromstring(xml).get("failures"), str(int(replace)))
                for value in private:
                    self.assertNotIn(value, report + xml + self.summary.read_text() + self.outputs.read_text())

        after.write_text(original.replace(old_url, old_url + "%zz"))
        reports = set(self.runner.iterdir())
        self.summary.write_text("Earlier check\n")
        self.assertEqual(self.run_action(options, 2, private_values=private), {})
        self.assertEqual(set(self.runner.iterdir()), reports)
        self.assertEqual(self.summary.read_text(), "Earlier check\n")

    @unittest.skipUnless(AMTOOL, "needs amtool")
    def test_disabling_resolved_notifications_fails_only_the_resolved_gate(self):
        private = "private-payment-webhook"
        default = self.checkout / "baseline.yml"
        disabled = self.checkout / "candidate.yml"
        sample = (ROOT / "demo/payment-routing-webhook.yml").read_text().replace("example.invalid", private + ".invalid")
        default.write_text(sample)
        disabled.write_text(sample.rstrip() + "\n        send_resolved: false\n")
        gate = "resolved-webhook-loss"
        for gates, before, after, failed in [(gate, default, disabled, 1), (gate, disabled, default, 0),
                                             ("webhook-target-removal\n" + gate, default, disabled, 1)]:
            with self.subTest(gates=gates, before=before.name):
                self.summary.write_text("")
                options = self.inputs(before=str(before), after=str(after), junit="true", **{"fail-on": gates})
                outputs = self.run_action(options, failed, private_values=(private,))
                report = Path(outputs.pop("report-path")).read_text()
                xml = Path(outputs.pop("junit-path")).read_text()
                expected = {"passed": str(not failed).lower(), "alerts": "2", "changed": "0",
                            "removed-from": "0", "resolved-webhook-failures": str(failed)}
                if "\n" in gates:
                    expected.update({"failed-alerts": "1", "webhook-target-failures": "0"})
                self.assertEqual(outputs, expected)
                page, warning = [w["alerts"][0] for w in json.loads(report)["webhooks"]]
                change = {"receiver": "payments-oncall", "before": 1, "after": 0, "removed": 1}
                self.assertEqual(page["resolved_webhook_losses"], [change] if failed else [])
                self.assertEqual(warning["resolved_webhook_losses"], [])
                if "\n" in gates:
                    self.assertEqual(page["failed_gates"], [gate])
                self.assertEqual(ElementTree.fromstring(xml).get("failures"), str(failed))
                full = self.summary.read_text()
                self.assertIn(gate, full)
                self.assertNotIn(private, report + xml + full + self.outputs.read_text())

    @unittest.skipUnless(AMTOOL, "needs amtool")
    def test_multiline_gates_report_overlapping_failures_once_and_expose_each_selected_output(self):
        webhook_config = ROOT / "demo/payment-routing-webhook.yml"
        overlap_config = ROOT / "demo/payment-routing-overlap.yml"
        gates = ["integration-removal", "duplicate-match-increase", "webhook-target-removal", "protected-removal"]
        options = {"fail-on": " integration-removal \r\n\r\n duplicate-match-increase\n"
                              "integration-removal\nwebhook-target-removal\nprotected-removal\n",
                   "protect-receivers": "payments-oncall"}
        for before, after, failed in ((webhook_config, overlap_config, 1), (overlap_config, webhook_config, 0)):
            with self.subTest(before=before):
                self.summary.write_text("")
                outputs = self.run_action(self.inputs(before=str(before), after=str(after), junit="true", **options),
                                          failed)
                report = json.loads(Path(outputs.pop("report-path")).read_bytes())
                junit = ElementTree.parse(outputs.pop("junit-path")).getroot()
                self.assertEqual(outputs, {"passed": str(not failed).lower(), "alerts": "2", "changed": "0",
                                           "removed-from": "0", "failed-alerts": str(failed), "protected-losses": "0",
                                           "integration-failures": str(failed), "integration-reductions": str(failed),
                                           "duplicate-match-increases": str(failed), "webhook-target-failures": str(failed)})
                self.assertEqual((report["schema_version"], report["fail_on"]), (2, gates))
                page, warning = [source["alerts"][0] for source in report["webhooks"]]
                self.assertEqual(page["failed_gates"], gates[:3] if failed else [])
                self.assertEqual(warning["failed_gates"], [])
                self.assertEqual((junit.get("tests"), junit.get("failures")), ("2", str(failed)))
                full = unescape(self.summary.read_text())
                self.assertIn(f"{failed} of 2 alerts failed at least one gate", full)
                for gate in gates:
                    self.assertIn(gate, full)
                if failed:
                    self.assertIn("webhook_configs", full)
                    self.assertIn('"payments-oncall" 1 → 2', full)

    @unittest.skipUnless(AMTOOL, "needs amtool")
    def test_repeat_only_keeps_the_single_gate_report_and_outputs(self):
        outputs = self.run_action(self.inputs(**{"fail-on": "removal\n\n removal\r\n"}), 0)
        report = json.loads(Path(outputs.pop("report-path")).read_bytes())
        self.assertEqual((report["schema_version"], report["fail_on"]), (1, "removal"))
        self.assertEqual(outputs, {"passed": "true", "alerts": "2", "changed": "1", "removed-from": "0"})

    @unittest.skipUnless(AMTOOL, "needs amtool")
    def test_duplicate_match_increase_and_cleanup_are_visible_with_the_same_receiver_set(self):
        duplicate = self.checkout / "two routes.yml"
        duplicate.write_text((self.checkout / self.after).read_text().replace("receiver: payments-audit",
                                                                              "receiver: payments-oncall"))
        for before, after, failed, old, new in ((self.before, duplicate.name, 1, 1, 2),
                                                (duplicate.name, self.before, 0, 2, 1)):
            with self.subTest(before=before):
                self.summary.write_text("")
                outputs = self.run_action(self.inputs(before=before, after=after, junit="true",
                                                      **{"fail-on": "duplicate-match-increase"}), failed)
                report = json.loads(Path(outputs.pop("report-path")).read_bytes())
                junit = ElementTree.parse(outputs.pop("junit-path")).getroot()
                self.assertEqual(outputs, {"passed": str(not failed).lower(), "alerts": "2", "changed": "0",
                                           "removed-from": "0", "duplicate-match-increases": str(failed)})
                page, warning = [capture["alerts"][0] for capture in report["webhooks"]]
                self.assertEqual(page["before_match_counts"], {"payments-oncall": old})
                self.assertEqual(page["after_match_counts"], {"payments-oncall": new})
                self.assertEqual(warning["duplicate_match_increases"], [])
                full = unescape(self.summary.read_text())
                self.assertIn(f'"payments-oncall" × {old}', full)
                self.assertIn(f'"payments-oncall" × {new}', full)
                self.assertEqual(junit.get("failures"), str(failed))
                evidence = junit.find(".//testcase/failure" if failed else ".//testcase/system-out")
                self.assertIsNotNone(evidence)
                self.assertEqual(json.loads(evidence.text), page)
                if failed:
                    self.assertIn('"payments-oncall" 1 → 2', evidence.get("message"))
                    self.assertIn('"payments-oncall" 1 → 2', full)

    @unittest.skipUnless(AMTOOL, "needs amtool")
    def test_integration_gate_reports_an_unchanged_receiver_and_counts_an_overlapping_loss_once(self):
        def config(name, template, hooks):
            contents = (self.checkout / template).read_text()
            oncall = "  - name: payments-oncall\n"
            entries = "".join(f"      - url: https://private.example.invalid/{i}\n" for i in range(hooks))
            (self.checkout / name).write_text(contents.replace(oncall, oncall + "    webhook_configs:\n" + entries))
            return name

        baseline = config("with fanout.yml", self.after, 2)
        # Both templates keep oncall. One also retires the audit copy from the page.
        for template, hooks, removed in ((self.after, 1, 0), (self.before, 1, 1), (self.after, 3, 0)):
            with self.subTest(template=template, hooks=hooks):
                proposed = config("proposed.yml", template, hooks)
                reductions = int(hooks < 2)
                self.summary.write_text("")
                outputs = self.run_action(self.inputs(before=baseline, after=proposed, junit="true",
                                                      **{"fail-on": "integration-removal"}), reductions)
                data = Path(outputs.pop("report-path")).read_text()
                xml = Path(outputs.pop("junit-path")).read_text()
                self.assertEqual(outputs, {"alerts": "2", "changed": str(removed), "removed-from": str(removed),
                                           "integration-failures": str(reductions), "integration-reductions": str(reductions),
                                           "passed": str(not reductions).lower()})
                page, warning = [capture["alerts"][0] for capture in json.loads(data)["webhooks"]]
                self.assertEqual(page["integration_reductions"], [
                    {"receiver": "payments-oncall", "integration": "webhook_configs", "before": 2, "after": 1}
                ] if reductions else [])
                self.assertEqual(warning["integration_reductions"], [])
                self.assertEqual(len(ElementTree.fromstring(xml).findall(".//failure")), reductions)
                for evidence in (unescape(self.summary.read_text()), data, xml):
                    self.assertNotIn("private.example.invalid", evidence)
                    if reductions:
                        self.assertIn("webhook_configs", evidence)

    @unittest.skipUnless(AMTOOL, "needs amtool")
    def test_optional_junit_uses_the_single_replay_on_both_verdicts(self):
        self.runner = self.runner / "with a\nline break"
        self.runner.mkdir()
        wrapper = self.root / "counting amtool"
        wrapper.write_text(f'#!/bin/sh\necho call >> "$0.calls"\nexec {shlex.quote(AMTOOL)} "$@"\n')
        wrapper.chmod(0o700)
        calls = Path(str(wrapper) + ".calls")
        saved = set()
        for gate, failures in (("any-change", 1), ("removal", 0)):
            with self.subTest(gate=gate):
                calls.write_text("")
                outputs = self.run_action(self.inputs(junit="true", amtool=str(wrapper), **{"fail-on": gate}), failures)
                self.assertEqual(len(calls.read_text().splitlines()), 4)  # Two distinct alerts in both configs.
                self.assertEqual(outputs["passed"], str(not failures).lower())
                path = Path(outputs["junit-path"])
                self.assertEqual((path.parent, path.suffix), (self.runner, ".xml"))
                self.assertNotIn(path, saved)
                json_path = Path(outputs["report-path"])
                saved.update((path, json_path))
                report = json.loads(json_path.read_bytes())
                document = ElementTree.parse(path).getroot()
                self.assertEqual((document.get("tests"), document.get("failures")), ("2", str(failures)))
                cases = document.findall("./testsuite/testcase")
                self.assertEqual([case.find("failure") is None for case in cases],
                                 [row["passed"] for source in report["webhooks"] for row in source["alerts"]])
        self.assertEqual(set(self.runner.iterdir()), saved)

    @unittest.skipUnless(AMTOOL, "needs amtool")
    def test_junit_output_publication_failure_cleans_up_both_files(self):
        self.summary.write_text("Earlier job summary\n", encoding="utf-8")
        self.assertEqual(self.run_action(self.inputs(junit="true"), 2, output_destination=self.checkout), {})
        self.assertEqual(list(self.runner.iterdir()), [])
        self.assertEqual(self.summary.read_text(), "Earlier job summary\n")

    @unittest.skipUnless(AMTOOL, "needs amtool")
    def test_protected_gate_preserves_literal_multiline_names_and_completed_reports(self):
        oncall = "--당직 팀  "
        for filename in (self.before, self.after):
            path = self.checkout / filename
            config = path.read_text().replace("payments-oncall", json.dumps(oncall, ensure_ascii=False))
            path.write_text(config, encoding="utf-8")
        triage_only = self.checkout / "triage only.yml"
        triage_only.write_text("route:\n  receiver: payments-triage\nreceivers:\n  - name: payments-triage\n")
        for proposed, protected, lost in (
            (self.before, [oncall, "payments-triage"], []),
            (triage_only.name, [oncall, "payments-audit", "payments-triage"], [oncall, "payments-audit"]),
        ):
            with self.subTest(proposed=proposed):
                self.summary.write_text("", encoding="utf-8")
                names = "\r\n".join([*reversed(protected), "", oncall, ""])
                options = {"before": self.after, "after": proposed, "fail-on": "protected-removal",
                           "protect-receivers": names}
                outputs = self.run_action(self.inputs(**options), int(bool(lost)))
                path = Path(outputs.pop("report-path"))
                self.assertEqual(path.parent, self.runner)
                self.assertEqual(outputs, {"passed": str(not lost).lower(), "alerts": "2", "changed": "1",
                                           "removed-from": "1", "protected-losses": str(int(bool(lost)))})
                report = json.loads(path.read_bytes())
                self.assertEqual(report["protected_receivers"], sorted(protected))
                self.assertEqual(report["summary"]["protected_losses"], int(bool(lost)))
                page, warning = [source["alerts"][0] for source in report["webhooks"]]
                self.assertEqual(page["removed_protected_receivers"], lost)
                self.assertEqual(warning["removed_protected_receivers"], [])
                self.assertEqual(page["passed"], not lost)
                self.assertTrue(warning["passed"])
                self.assertIn(oncall, self.summary.read_text())

    @unittest.skipUnless(AMTOOL and shutil.which("git"), "needs amtool and git")
    def test_separate_repo_and_pinned_captures_ignore_dirty_worktree(self):
        repo = self.checkout / "configuration repo"
        repo.mkdir()
        config = "routes.yml"
        directory = "--historical captures"
        page = directory + "/" + self.page
        warning = directory + "/nested/" + self.warning
        (repo / directory / "nested").mkdir(parents=True)

        def git(*args):
            return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com",
                                            "-c", "commit.gpgsign=false", *args], cwd=repo, text=True).strip()

        git("init", "--quiet")
        for path, target in ((self.before, config), (self.page, page), (self.warning, warning)):
            shutil.copyfile(self.checkout / path, repo / target)
        git("add", "--", config, directory)
        git("commit", "-qm", "Baseline and historical captures")
        base = git("rev-parse", "HEAD")
        shutil.copyfile(self.checkout / self.after, repo / config)
        (repo / page).unlink()
        (repo / warning).write_text("new capture pending", encoding="utf-8")
        git("commit", "-qam", "Add audit routing")
        head = git("rev-parse", "HEAD")
        (repo / config).unlink()
        (repo / directory / "untracked.json").write_text("untracked capture", encoding="utf-8")
        options = {"repo": repo.name, "before": config, "after": config, "before-ref": base,
                   "after-ref": head, "webhook-ref": base, "fail-on": "removal"}
        for selection in ({"webhooks": f"{page}\n{warning}"}, {"webhooks": "", "webhook-dir": directory}):
            with self.subTest(selection=selection):
                outputs = self.run_action(self.inputs(**options, **selection), 0)
                report = json.loads(Path(outputs.pop("report-path")).read_bytes())
                self.assertEqual(outputs, {"passed": "true", "alerts": "2", "changed": "1", "removed-from": "0"})
                self.assertEqual((report["before"]["commit"], report["after"]["commit"]), (base, head))
                self.assertEqual([capture["path"] for capture in report["webhooks"]], [page, warning])
                for capture in report["webhooks"]:
                    digest = hashlib.sha256((self.checkout / Path(capture["path"]).name).read_bytes()).hexdigest()
                    self.assertEqual((capture["commit"], capture["sha256"]), (base, digest))
                self.assertEqual(report["webhooks"][0]["alerts"][0]["added_receivers"], ["payments-audit"])
                if "webhook-dir" in selection:
                    self.assertEqual(report["webhook_directory"], {"path": directory, "files": 2, "commit": base})
                else:
                    self.assertNotIn("webhook_directory", report)
        self.assertFalse((repo / config).exists())

    @unittest.skipUnless(AMTOOL and shutil.which("git"), "needs amtool and git")
    def test_include_webhook_ref_replays_modified_capture_and_publishes_both_revisions(self):
        def git(*args):
            return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com",
                                            "-c", "commit.gpgsign=false", *args], cwd=self.checkout, text=True).strip()

        directory = "saved captures"
        relative = directory + "/payment.json"
        capture = self.checkout / relative
        capture.parent.mkdir()
        git("init", "--quiet")
        shutil.copyfile(self.checkout / self.warning, capture)
        git("add", "--", relative)
        git("commit", "-qm", "Save the warning")
        base = git("rev-parse", "HEAD")
        shutil.copyfile(self.checkout / self.page, capture)
        git("commit", "-qam", "Replace the warning with a page")
        head = git("rev-parse", "HEAD")
        capture.write_text("uncommitted changes must not be read")

        options = self.inputs(webhooks="", junit="true", **{"webhook-dir": directory, "webhook-ref": base})
        pinned = self.run_action(options, 0)
        self.assertEqual((pinned["passed"], pinned["alerts"]), ("true", "1"))
        outputs = self.run_action({**options, "include-webhook-ref": head}, 1)
        self.assertEqual((outputs["passed"], outputs["alerts"], outputs["changed"]), ("false", "2", "1"))
        report = json.loads(Path(outputs["report-path"]).read_bytes())
        self.assertEqual([(w["path"], w["commit"], w["alerts"][0]["passed"]) for w in report["webhooks"]],
                         [(relative, base, True), (relative, head, False)])
        suites = ElementTree.parse(outputs["junit-path"]).getroot().findall("testsuite")
        self.assertEqual([(s.find("properties/property[@name='webhook.commit']").get("value"), s.get("failures"))
                          for s in suites], [(base, "0"), (head, "1")])

        git("commit", "-qam", "Commit an invalid replacement")
        saved = set(self.runner.iterdir())
        self.assertEqual(self.run_action({**options, "include-webhook-ref": "HEAD"}, 2), {})
        self.assertEqual(set(self.runner.iterdir()), saved)

    @unittest.skipUnless(AMTOOL, "needs amtool")
    def test_working_directory_selection_keeps_failing_report(self):
        for key in ("webhooks", "webhook-dir"):
            self.assertFalse(self.metadata["inputs"][key]["required"])
        directory = Path("--local incident captures")
        (self.checkout / directory).mkdir()
        shutil.copyfile(self.checkout / self.page, self.checkout / directory / self.page)
        outputs = self.run_action(self.inputs(webhooks="", **{"webhook-dir": str(directory)}), 1)
        report = json.loads(Path(outputs.pop("report-path")).read_bytes())
        self.assertEqual(outputs, {"passed": "false", "alerts": "1", "changed": "1", "removed-from": "0"})
        self.assertEqual(report["webhook_directory"], {"path": str(directory), "files": 1})
        self.assertEqual(report["webhooks"][0]["path"], str(directory / self.page))

    @unittest.skipUnless(AMTOOL, "needs amtool")
    def test_capture_directory_containing_runner_outputs(self):
        capture = self.runner / self.page
        shutil.copyfile(self.checkout / self.page, capture)
        options = self.inputs(webhooks="", **{"webhook-dir": str(self.runner), "fail-on": "removal"})
        outputs = self.run_action(options, 0)
        path = Path(outputs["report-path"])
        self.assertEqual(path.suffix, ".json")
        report = json.loads(path.read_bytes())
        self.assertEqual([source["path"] for source in report["webhooks"]], [str(capture)])
        self.assertEqual(set(self.runner.iterdir()), {capture, path})

        # A report left in the corpus by a previous step is an ordinary invalid input.
        summary = self.summary.read_text()
        self.assertEqual(self.run_action(options, 2), {})
        self.assertEqual(self.summary.read_text(), summary)
        self.assertEqual(set(self.runner.iterdir()), {capture, path})
        self.assertEqual(json.loads(path.read_bytes()), report)

    def test_setup_and_input_errors_publish_no_verdict_or_report(self):
        self.summary.write_text("Earlier job summary\n", encoding="utf-8")
        (self.checkout / "bad webhook").write_text('{"truncatedAlerts":1,"alerts":[]}', encoding="utf-8")
        (self.checkout / "broken routes.yml").write_text("route: [", encoding="utf-8")
        (self.checkout / "valid captures").mkdir()
        shutil.copyfile(self.checkout / self.page, self.checkout / "valid captures/page.json")
        (self.checkout / "incomplete captures").mkdir()
        shutil.copyfile(self.checkout / "bad webhook", self.checkout / "incomplete captures/broken.json")
        for invalid in ({"before": ""}, {"after": ""}, {"webhooks": " \r\n"}, {"fail-on": "invalid"},
                        {"fail-on": " \r\n\t"}, {"fail-on": "removal\ninvalid"}, {"fail-on": "removal,any-change"},
                        {"junit": "True"}, {"junit": ""}, {"junit": "true", "before": "missing"},
                        {"protect-receivers": "payments-oncall"}, {"fail-on": "protected-removal"},
                        {"fail-on": "protected-removal", "protect-receivers": "payments-triage\nnever-matched"},
                        {"fail-on": "protected-removal", "protect-receivers": "payments-oncall\r\n   \r\n"},
                        {"webhook-dir": "valid captures"}, {"webhooks": "", "webhook-dir": "incomplete captures"},
                        {"webhooks": "", "webhook-dir": "missing directory"}, {"after": "broken routes.yml"},
                        {"webhooks": self.page + "\nbad webhook"}, {"amtool": str(self.root / "missing binary")},
                        {"amtool": "", "amtool-version": "unsupported-offline-test-version"}):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.run_action(self.inputs(**invalid), 2), {})
                self.assertEqual(self.summary.read_text(), "Earlier job summary\n")
                self.assertEqual(list(self.runner.iterdir()), [])
