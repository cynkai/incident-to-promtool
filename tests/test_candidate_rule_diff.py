import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile

from candidate_archive import PassingRulesWriter


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "incident_to_promtool.py"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))
GIT = shutil.which("git")
RULE = b"groups: []\n"


class CandidateRuleDiffTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.archive = self.root / "passing rules.zip"

    def write_archive(self, candidates, *, baseline=None, evidence=False):
        with ZipFile(self.archive, "w") as archive:
            writer = PassingRulesWriter(archive, include_evidence=evidence)
            if baseline is not None:
                writer.add_baseline(baseline)
            for name, rules in candidates:
                docs = {"markdown": b"# report\n", "json": b"{}\n"} if evidence else None
                writer.add(name, rules, evidence=docs)
            writer.finish("strict")

    def exported(self, *options, status=0):
        result = subprocess.run(
            [sys.executable, "-S", CLI, "export-candidate", self.archive, *options], cwd=self.root,
            env={**os.environ, "PATH": "", "PYTHONPATH": "", "PROMTOOL": ""}, capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode, status, result.stderr.decode(errors="replace"))
        if status:
            self.assertEqual(result.stdout, b"")
        return result.stdout

    def assert_applies(self, original, patch, winner):
        with tempfile.TemporaryDirectory(dir=self.root) as temp:
            checkout = Path(temp)
            for index, data in enumerate(original, 1):
                (checkout / f"rules-{index}.yml").write_bytes(data)
            applied = subprocess.run([GIT, "apply", "--whitespace=nowarn", "-p1", "-"], input=patch, cwd=checkout,
                                     capture_output=True, timeout=15)
            self.assertEqual(applied.returncode, 0, applied.stderr)
            self.assertEqual({p.name: p.read_bytes() for p in checkout.iterdir()},
                             {f"rules-{i}.yml": data for i, data in enumerate(winner, 1)})

    def write_current(self, contents):
        options = []
        for number, data in enumerate(contents):
            current = self.root / f"local rule {number}.yml"
            current.write_bytes(data)
            options.extend(("--against", current))
        return options

    @unittest.skipUnless(GIT, "git apply is needed to verify the generated patch")
    def test_v1_and_v2_explicit_ordered_rules_produce_applicable_byte_preserving_patches(self):
        before = [b"# old\r\n# original tail", RULE, b"# prior comment\n"]
        after = ["# 조정\r\n# revised tail".encode(), RULE, b"# new final line", b"# fourth file\r\n"]
        selected = "region / 변경"
        current = self.write_current(before)
        for evidence in (False, True):
            with self.subTest(evidence=evidence):
                self.write_archive([("unchanged", before), (selected, after)], evidence=evidence)
                self.exported("--diff", "--candidate", selected, status=2)
                self.exported("--diff", *current, status=2)
                self.assertEqual(self.exported("--diff", "--candidate", "unchanged", *current), b"")
                patch = self.exported("--diff", "--candidate", selected, *current)
                self.assertNotIn(b"local rule", patch)
                self.assertNotIn(b"rules-2.yml", patch)
                self.assertIn(b"\\ No newline at end of file", patch)
                self.assert_applies(before, patch, after)

    @unittest.skipUnless(GIT, "git apply is needed to verify creation and deletion of empty rule files")
    def test_default_diff_adds_and_removes_empty_and_nonempty_file_slots(self):
        fewer = [RULE]
        more = [RULE, b"", b"# recording rules\r\n"]
        for before, winner in ((fewer, more), (more, fewer)):
            with self.subTest(number_of_slots=len(winner)):
                self.write_archive([("winner", winner)], baseline=before)
                patch = self.exported("--diff")
                self.assertNotIn(b"rules-1.yml", patch)
                self.assert_applies(before, patch, winner)
                self.assertEqual(self.exported("--diff", *self.write_current(winner)), b"")

    def test_invalid_option_combinations_and_missing_inputs_produce_no_patch(self):
        self.write_archive([("trial", [RULE, b"# second\n"])], baseline=[b"# changed\n", b"# previous\n"])
        first, missing = self.root / "local.yml", self.root / "missing.yml"
        first.write_bytes(b"# local change\n")
        for options in (
            ["--list", "--against", first], ["--output-dir", "new export", "--against", first],
            ["--diff", "--format=json"], ["--diff", "--include-evidence"], ["--diff", "--also-passed", self.archive],
            ["--diff", "--candidate", "missing"], ["--diff", "--against", first, "--against", missing],
        ):
            with self.subTest(options=options):
                self.exported(*options, status=2)
        self.assertFalse((self.root / "new export").exists())
        self.write_archive([], baseline=[RULE])
        self.exported("--diff", status=2)
        self.archive.write_bytes(b"incomplete zip")
        self.exported("--diff", status=2)

    def test_corrupt_rule_payloads_on_either_side_never_publish_a_partial_patch(self):
        self.write_archive([("winner", [b"# new first\n", b"# new second\n"])],
                           baseline=[b"# old first\n", b"# old second\n"])
        with ZipFile(self.archive) as archive:
            members = {name: archive.read(name) for name in archive.namelist()}
            manifest = json.loads(members["manifest.json"])
        for row in (manifest["baseline_rules"], manifest["candidates"][0]["rules"]):
            with self.subTest(second_rule=row[1]):
                corrupt = f"rules/{row[1]}.yml"
                with ZipFile(self.archive, "w") as archive:
                    for name, data in members.items():
                        archive.writestr(name, data + (b"# altered\n" if name == corrupt else b""))
                self.exported("--diff", status=2)

    @unittest.skipUnless(GIT and PROMTOOL, "promtool and git apply are needed for a native round trip")
    def test_archived_diff_reconstructs_exact_native_winner_and_later_run_records_its_current_baseline(self):
        demo = ROOT / "demo"
        before = (demo / "before.rules.yml").read_bytes()
        after = (demo / "after.rules.yml").read_bytes()
        baseline = self.root / "current rule.yml"
        trial = self.root / "proposed rule.yml"
        baseline.write_bytes(before)
        trial.write_bytes(after)
        fixture = "payment.test.yml"

        def run(*options, status=0):
            result = subprocess.run([sys.executable, CLI, *options], cwd=self.root, capture_output=True, timeout=30)
            self.assertEqual(result.returncode, status, result.stderr)

        run(demo / "demo.json", "--matrix", demo / "incident.matrix.json", "--output", fixture)
        common = ["compare-candidates", fixture, "--before", baseline, "--include-baseline", "--promtool", PROMTOOL]
        report = self.root / "selection.json"
        run(*common, "--candidate", "slow", baseline, "--candidate", "winner", trial,
            "--json-report", report, "--export-passing", self.archive, status=1)
        rows = json.loads(report.read_bytes())["candidates"]
        self.assertEqual([(row["name"], row["passed"]) for row in rows], [("slow", False), ("winner", True)])
        trial.unlink()
        baseline.unlink()
        patch = self.exported("--diff")
        self.assert_applies([before], patch, [after])
        selected = self.root / "exported"
        self.exported("--output-dir", selected)
        actual = selected / "rules-1.yml"
        self.assertEqual(actual.read_bytes(), after)
        baseline.write_bytes(actual.read_bytes())
        old = self.archive.rename(self.root / "previous-stage.zip")
        original = old.read_bytes()
        run(*common, "--from-passing", old, "--export-passing", self.archive)
        self.assertEqual(self.exported("--diff"), b"")
        self.assertEqual(old.read_bytes(), original)
