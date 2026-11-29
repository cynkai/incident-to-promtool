import hashlib
from html import unescape
from itertools import zip_longest
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile

from candidate_archive import PassingRulesWriter


CLI = Path(__file__).resolve().parents[1] / "incident_to_promtool.py"
NAME = "payment / canary"
SHARED = b"# common recording rule\r\ngroups: []\r\n"
OLD = b"# baseline\ngroups: []\n"
NEW = b"# candidate\ngroups: []\n"
OTHER = b"# unrelated\ngroups: []\n"


def digest(contents):
    return None if contents is None else hashlib.sha256(contents).hexdigest()


class CandidateCurrentStateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.archive = self.root / "passing.zip"

    def write_archive(self, baseline, candidates, *, evidence=False):
        with ZipFile(self.archive, "w") as archive:
            writer = PassingRulesWriter(archive, include_evidence=evidence)
            if baseline is not None:
                writer.add_baseline(baseline)
            for name, rules in candidates:
                writer.add(name, rules, evidence={"markdown": b"review\n", "json": b"{}\n"} if evidence else None)
            writer.finish("strict")

    def cli(self, *options, status):
        run = subprocess.run(
            [sys.executable, "-S", CLI, "export-candidate", self.archive, *options], cwd=self.root,
            env={**os.environ, "PATH": "", "PYTHONPATH": "", "PROMTOOL": ""}, capture_output=True, timeout=15,
        )
        self.assertEqual(run.returncode, status, run.stderr.decode(errors="replace"))
        if status == 2:
            self.assertEqual(run.stdout, b"")
            self.assertTrue(run.stderr)
        return run.stdout

    def current(self, values):
        paths = [f"rule {len(values) - index}.yml" for index in range(len(values))]
        for path, data in zip(paths, values):
            (self.root / path).write_bytes(data)
        return paths

    def check(self, paths, *options, status=0):
        against = [arg for path in paths for arg in ("--against", path)]
        return self.cli("--check-current", *against, *options, status=status)

    def assert_report(self, paths, baseline, current, candidate, *, status, expectation, passed, matches, name=NAME):
        options = [] if expectation is None else ["--expect", expectation]
        output = self.check(paths, "--format=json", "--candidate", name, *options, status=int(not passed))
        rows = []
        for i, (old, live, new) in enumerate(zip_longest(baseline, current, candidate)):
            rows.append({"slot": i + 1, "path": paths[i] if i < len(paths) else None,
                         "baseline_sha256": digest(old), "current_sha256": digest(live),
                         "candidate_sha256": digest(new), "match": matches[i]})
        self.assertEqual(json.loads(output), {
            "schema_version": 1, "candidate": name, "status": status, "expectation": expectation or "either",
            "passed": passed, "files": rows,
        })

    def test_exit_status_and_complete_ordered_report_for_full_partial_and_unrelated_files(self):
        base = [SHARED, OLD, OLD]
        winner = [SHARED, NEW, NEW]
        self.write_archive(base, [(NAME, winner)], evidence=True)
        original_zip = self.archive.read_bytes()
        cases = [
            (base, "baseline", ["both", "baseline", "baseline"], ["either", "baseline"]),
            (winner, "candidate", ["both", "candidate", "candidate"], ["either", "candidate"]),
            ([SHARED, NEW, OLD], "partial", ["both", "candidate", "baseline"], []),
            ([OTHER, NEW, OLD], "drifted", ["neither", "candidate", "baseline"], []),
        ]
        for live, status, matches, accepted in cases:
            paths = self.current(live)
            for expect in (None, "baseline", "candidate"):
                with self.subTest(status=status, expect=expect):
                    self.assert_report(paths, base, live, winner, status=status, expectation=expect,
                                       passed=(expect or "either") in accepted, matches=matches)
            self.assertEqual([(self.root / path).read_bytes() for path in paths], live)
        self.assertEqual(self.archive.read_bytes(), original_zip)

    def test_duplicate_rule_slots_are_retained_and_swapped_files_drift(self):
        identical = [OLD, SHARED, OLD]
        self.write_archive(identical, [(NAME, identical)])
        first, second = self.current([OLD, SHARED])
        for expect in ("baseline", "candidate", "either"):
            with self.subTest(expect=expect):
                self.assert_report([first, second, first], identical, identical, identical, status="unchanged",
                                   expectation=expect, passed=True, matches=["both", "both", "both"])
        swapped = [SHARED, OLD, OLD]
        self.assert_report([second, first, first], identical, swapped, identical, status="drifted",
                           expectation=None, passed=False, matches=["neither", "neither", "both"])

    def test_trailing_absence_matches_only_the_side_without_the_slot_and_empty_is_a_real_file(self):
        cases = [
            ([OLD], [OLD, b""], [OLD], "baseline", ["both", "baseline"]),
            ([OLD], [OLD, b""], [OLD, b""], "candidate", ["both", "candidate"]),
            ([OLD, b""], [OLD], [OLD], "candidate", ["both", "candidate"]),
            ([OLD, b""], [OLD], [OLD, b""], "baseline", ["both", "baseline"]),
            ([OLD, SHARED], [NEW], [NEW, SHARED], "partial", ["candidate", "baseline"]),
            ([OLD, b""], [NEW, b""], [NEW], "drifted", ["candidate", "neither"]),
            ([OLD], [NEW], [NEW, b""], "drifted", ["candidate", "neither"]),
        ]
        for base, winner, live, status, matches in cases:
            with self.subTest(base=base, winner=winner, live=live):
                self.write_archive(base, [(NAME, winner)])
                self.assert_report(self.current(live), base, live, winner, status=status, expectation="either",
                                   passed=status in ("baseline", "candidate"), matches=matches)

    def test_default_markdown_for_mismatch_lists_all_files_and_exact_candidate_selection(self):
        other = "rollout | 서울"
        self.write_archive([SHARED, OLD], [(NAME, [SHARED, NEW]), (other, [OTHER, NEW])])
        paths = self.current([SHARED, NEW])
        self.check(paths, status=2)
        self.check(paths, "--candidate", other.upper(), status=2)
        self.assert_report(paths, [SHARED, OLD], [SHARED, NEW], [OTHER, NEW], status="partial", expectation=None,
                           passed=False, matches=["baseline", "candidate"], name=other)
        result = self.check(paths, "--candidate", other, status=1)
        self.assertEqual(result, self.check(paths, "--candidate", other, "--format=markdown", status=1))
        markdown = unescape(result.decode("utf-8"))
        for value in (other, *paths, "partial", "either"):
            self.assertIn(value, markdown)
        self.assertLess(markdown.index(paths[0]), markdown.index(paths[1]))

    def test_legacy_unreadable_or_incompatible_inputs_emit_no_state(self):
        paths = self.current([SHARED, NEW])
        for evidence in (False, True):
            self.write_archive(None, [(NAME, [SHARED, NEW])], evidence=evidence)
            self.check(paths, status=2)
        self.write_archive([SHARED, OLD], [])
        self.check(paths, status=2)
        self.write_archive([SHARED, OLD], [(NAME, [SHARED, NEW])])
        self.check([], status=2)
        for path in ("missing.yml", "."):
            self.check([paths[0], path], status=2)
        for options in (["--list"], ["--diff"], ["--explain"], ["--also-passed", self.archive],
                        ["--output-dir", "not-created"], ["--include-evidence"], ["--expect=partial"], ["--format=yaml"]):
            with self.subTest(options=options):
                self.check(paths, *options, status=2)
        self.cli("--diff", "--against", paths[0], "--expect=baseline", status=2)
        self.assertFalse((self.root / "not-created").exists())

    def test_corrupt_second_baseline_or_candidate_payload_rejects_even_when_local_hashes_match(self):
        self.write_archive([SHARED, OLD], [(NAME, [SHARED, NEW])])
        with ZipFile(self.archive) as archive:
            members = {name: archive.read(name) for name in archive.namelist()}
        for damaged in (OLD, NEW):
            with self.subTest(damaged=damaged):
                suspect = f"rules/{digest(damaged)}.yml"
                with ZipFile(self.archive, "w") as archive:
                    for name, data in members.items():
                        archive.writestr(name, data + (b"changed" if name == suspect else b""))
                self.check(self.current([SHARED, NEW]), "--format=json", status=2)

    @unittest.skipUnless(os.name == "posix" and os.fsdecode(b"\xff") == "\udcff", "needs POSIX surrogateescape")
    def test_current_filename_bytes_round_trip_in_json_and_remain_printable_in_markdown(self):
        self.write_archive([OLD], [(NAME, [NEW])])
        raw = b"live-\xff.yml"
        (self.root / os.fsdecode(raw)).write_bytes(NEW)
        report = json.loads(self.check([raw], "--format=json").decode("utf-8"))
        self.assertEqual(os.fsencode(report["files"][0]["path"]), raw)
        markdown = unescape(self.check([raw]).decode("utf-8"))
        self.assertIn(r"live-\udcff.yml", markdown)
