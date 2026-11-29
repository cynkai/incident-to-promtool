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
            "#!/usr/bin/env python3\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n",
            encoding="utf-8",
        )
        recorder.chmod(0o755)

    def recorded_arguments(self, *shell_arguments):
        result = subprocess.run(
            ["sh", *shell_arguments], cwd=self.directory,
            env={**os.environ, "PATH": str(self.directory) + os.pathsep + os.environ["PATH"]},
            check=True, capture_output=True, text=True, timeout=10,
        )
        return json.loads(result.stdout)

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
        report = {"commits": {"before": before, "after": after}}
        for separator in ("\n", "\r", "\u2028"):
            with self.subTest(separator=repr(separator)):
                path = f"fixture-start{separator}```sh{separator}한글_'end.yml"
                argv = ["compare", "--before-ref=base", "--after-ref=head", "--gate=strict", "--", path]
                markdown = write_replay_script(self.script, argv, report, installed_promtool=False)

                expected = ["compare", f"--before-ref={before}", f"--after-ref={after}", "--gate=strict", "--", path]
                self.assertEqual(self.recorded_arguments(self.script), expected)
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
