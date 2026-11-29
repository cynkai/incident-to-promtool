import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

from scripts.replay_command import write_replay_script


SHELL_BLOCK = re.compile(
    r"^(?P<fence>`{3,})(?:sh|bash|shell)\s*\n(?P<command>.*?)^(?P=fence)[ \t]*$",
    re.MULTILINE | re.DOTALL,
)


@unittest.skipUnless(shutil.which("sh"), "POSIX shell is required to execute a replay artifact")
class ReplayCommandTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.script = self.directory / "replay.sh"
        recorder = self.directory / "incident-to-promtool"
        recorder.write_text(
            "#!/usr/bin/env python3\nimport json, sys\n"
            "print(json.dumps({'argv': sys.argv[1:], 'stdin': sys.stdin.read()}))\n",
            encoding="utf-8",
        )
        recorder.chmod(0o755)

    def recorded_command(self, *shell_arguments):
        result = subprocess.run(
            ["sh", *shell_arguments], cwd=self.directory,
            env={**os.environ, "PATH": str(self.directory) + os.pathsep + os.environ["PATH"]},
            input="", check=True, capture_output=True, text=True, timeout=10,
        )
        return json.loads(result.stdout)

    def recorded_arguments(self, *shell_arguments):
        return self.recorded_command(*shell_arguments)["argv"]

    def test_heredoc_round_trips_input_names_in_script_and_pasted_command(self):
        paths = ["--fixture-inputs-manifest=-", "INCIDENT_FIXTURE_INPUTS", "목표 '$PATH' `기록`.yml"]
        summaries = ['capture/"EOF" $HOME & 끝.json', "EOF", "plain.json"]
        policy = "정책 <<'EOF'.json"
        rows = []
        for i, (path, summary) in enumerate(zip(paths, summaries, strict=True)):
            rows.append({"role": "fixture", "path": path, "sha256": f"{i:064x}"})
            rows.append({"role": "capture_summary", "path": summary, "sha256": "2" * 64})
        rows.append({"role": "timeline_policy", "path": policy, "sha256": "3" * 64})
        digest = "ab" * 32
        report = {"commits": {"before": "a" * 40, "after": "b" * 40},
                  "fixture_inputs": rows, "fixture_inputs_sha256": digest}
        options = [f"--capture-summary={name}" for name in summaries] + [f"--timeline-policy={policy}"]
        argv = ["compare", "--before-ref=base", "--after-ref=head", "--fixture-inputs-sha256=record",
                *options, "--", *paths]
        markdown = write_replay_script(self.script, argv, report, installed_promtool=True)
        command, = [match["command"] for match in SHELL_BLOCK.finditer(markdown)]
        override = "--promtool=my tool"
        for recorded, extras in (
            (self.recorded_command(self.script, override), [override]),
            (self.recorded_command("-c", command, "sh", "irrelevant arguments"), []),
        ):
            arguments = recorded["argv"]
            separator = arguments.index("--")
            self.assertEqual(arguments[separator + 1:], paths)
            for option in options:
                self.assertIn(option, arguments[:separator])
            self.assertEqual([arg for arg in arguments[:separator] if arg.startswith("--promtool")], extras)
            self.assertIn("--fixture-inputs-manifest=-", arguments[:separator])
            self.assertIn(f"--fixture-inputs-sha256={digest}", arguments[:separator])
            manifest = json.loads(recorded["stdin"])
            self.assertEqual(manifest["fixture_inputs_sha256"], digest)
            self.assertEqual(manifest["fixture_inputs"], rows)

    def test_manifest_size_limits_inline_command_but_not_full_script(self):
        digest = "1" * 64
        for count in (128, 1600):
            with self.subTest(count=count):
                paths = [f"f{i:x}" for i in range(count)]
                argv = ["compare", "--before-ref=base", "--after-ref=head", "--fixture-inputs-sha256=record",
                        "--", *paths]
                report = {"commits": {"before": "a" * 40, "after": "b" * 40}, "fixture_inputs_sha256": digest}
                if count == 128:
                    old_markdown = write_replay_script(self.script, argv, report, installed_promtool=False)
                    old_command, = [match["command"] for match in SHELL_BLOCK.finditer(old_markdown)]
                    for run in (self.recorded_command(self.script), self.recorded_command("-c", old_command)):
                        self.assertEqual(run["stdin"], "")
                        self.assertIn(f"--fixture-inputs-sha256={digest}", run["argv"])
                        self.assertNotIn("--fixture-inputs-manifest=-", run["argv"])

                rows = [{"role": "fixture", "path": path, "sha256": f"{i:064x}"} for i, path in enumerate(paths)]
                report["fixture_inputs"] = rows
                markdown = write_replay_script(self.script, argv, report, installed_promtool=False)
                self.assertIsNone(SHELL_BLOCK.search(markdown))
                self.assertIn("replay-script-path", markdown)
                run = self.recorded_command(self.script)
                self.assertEqual(run["argv"][run["argv"].index("--") + 1:], paths)
                self.assertIn("--fixture-inputs-manifest=-", run["argv"])
                self.assertGreater(len(run["stdin"].encode()), (8 if count == 128 else 128) * 1024)
                self.assertEqual(json.loads(run["stdin"])["fixture_inputs"], rows)

    def test_pinned_fixtures_and_extra_options_survive_shell_and_markdown(self):
        before, after, fixture = "a" * 40, "b" * 40, "c" * 40
        report = {"commits": {"before": before, "after": after}, "fixture_commit": fixture}
        options = [
            "--gate=regressions", "--before-rule-file=rules/old 'page'.yml",
            '--after-rule-file=rules/new "page".yml', "--timeline-policy=결제 정책.json",
        ]
        paths = ["captures/결제 '지연' ```.yml", "--", "--after-ref=ordinary-filename"]
        argv = ["compare", "--before-ref=main~1", "--after-ref=main", "--fixture-ref=evidence",
                *options, "--", *paths]
        expected = ["compare", f"--before-ref={before}", f"--after-ref={after}", f"--fixture-ref={fixture}", *options]
        markdown = write_replay_script(self.script, argv, report, installed_promtool=True)

        overrides = ["--promtool=custom tools/promtool", "--json-report=reports/결과 'local'.json"]
        self.assertEqual(self.recorded_arguments(self.script, *overrides), [*expected, *overrides, "--", *paths])
        command, = [match["command"] for match in SHELL_BLOCK.finditer(markdown)]
        # An inline command is pasted into an existing shell, which can already have positional arguments.
        self.assertEqual(self.recorded_arguments("-c", command, "sh", "irrelevant"), [*expected, "--", *paths])
        self.assertNotIn("$@", command)

    def test_sha256_bundle_keeps_option_shaped_archive_names(self):
        before, after = "ab" * 32, "cd" * 32
        report = {"commits": {"before": before, "after": after}}
        policy = "--bundle-coverage-policy=policies/monday coverage.json"
        paths = ["--bundle-ref=looks-like-option.zip", "--after-ref=tag", "captures/a&b.zip"]
        argv = ["compare-bundle", "--bundle-ref=topic", "--after-ref=topic~2", policy, "--", *paths]
        write_replay_script(self.script, argv, report, installed_promtool=False)

        expected = ["compare-bundle", f"--bundle-ref={before}", f"--after-ref={after}", policy, "--", *paths]
        self.assertEqual(self.recorded_arguments(self.script), expected)

    def test_control_characters_keep_exact_artifact_arguments_and_hide_inline_command(self):
        before, after = "1" * 40, "2" * 40
        digest = "d" * 64
        report = {"commits": {"before": before, "after": after}, "fixture_inputs_sha256": digest}
        for separator in ("\n", "\r", "\u2028"):
            with self.subTest(separator=repr(separator)):
                path = f"fixture-start{separator}INCIDENT_FIXTURE_INPUTS{separator}```sh{separator}한글_'end.yml"
                rows = [{"role": "fixture", "path": path, "sha256": "3" * 64}]
                report["fixture_inputs"] = rows
                argv = ["compare", "--before-ref=base", "--after-ref=head", "--gate=strict",
                        "--fixture-inputs-sha256=record", "--", path]
                markdown = write_replay_script(self.script, argv, report, installed_promtool=False)

                run = self.recorded_command(self.script)
                self.assertEqual(run["argv"][run["argv"].index("--") + 1:], [path])
                self.assertEqual(json.loads(run["stdin"])["fixture_inputs"], rows)
                self.assertIn("replay-script-path", markdown)
                self.assertNotIn("fixture-start", markdown)
                self.assertNotIn("incident-to-promtool compare", markdown)

    def test_long_fixture_list_is_complete_in_the_script(self):
        before, after = "a" * 40, "c" * 40
        report = {"commits": {"before": before, "after": after}}
        paths = [f"payments/경보 대응 훈련/checkpoint-{index:04}.test.yml" for index in range(300)]
        argv = ["compare", "--before-ref=base", "--after-ref=head", "--", *paths]
        markdown = write_replay_script(self.script, argv, report, installed_promtool=True)

        self.assertIn("replay-script-path", markdown)
        self.assertNotIn("checkpoint-", markdown)
        expected = ["compare", f"--before-ref={before}", f"--after-ref={after}", "--", *paths]
        self.assertEqual(self.recorded_arguments(self.script), expected)
