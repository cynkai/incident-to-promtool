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
from unittest.mock import patch
from xml.etree import ElementTree
from zipfile import ZipFile

from incident_to_promtool_demo.holdout import holdout_summary, run_holdout_demo


CLI = Path(__file__).resolve().parents[1] / "incident_to_promtool.py"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))
HAS_SWEEP = bool(PROMTOOL and importlib.util.find_spec("yaml"))
IMMEDIATE = "for=0s, keep_firing_for=1m"
DELAYED = "for=1m, keep_firing_for=1m"


class HoldoutDemoTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.scratch = self.root / "relative temp"
        self.scratch.mkdir()

    def cli(self, *args, cwd=None, promtool=None):
        cwd = cwd or self.root
        env = dict(os.environ, PATH="", PROMTOOL=str(promtool or PROMTOOL or "absent"),
                   TMPDIR=os.path.relpath(self.scratch, cwd))
        return subprocess.run([sys.executable, CLI, *args], cwd=cwd, env=env, capture_output=True, timeout=40)

    @unittest.skipUnless(HAS_SWEEP, "promtool and PyYAML are required for the training sweep")
    def test_training_survivors_get_fresh_evidence_from_only_the_holdout_fixture(self):
        demo = self.cli("demo", "--holdout", "--output-dir", "complete review")
        self.assertEqual(demo.returncode, 0, demo.stderr)
        self.assertIn("9 settings tested → 2 passed both training incidents → 1 passed the held-out spike",
                      demo.stdout.decode())
        self.assertIn(b"Unexpected firing at 1m, 2m", demo.stdout)
        saved = self.root / "complete review"
        self.assertEqual({p.name for p in saved.iterdir()}, {
            "flapping.incident.json", "flapping.matrix.json", "incident.json", "incident.matrix.json",
            "spike.incident.json", "spike.matrix.json", "baseline.rules.yml", "sweep.policy.json", "queue.test.yml",
            "capture.json", "recovery.test.yml", "recovery.capture.json", "spike.test.yml", "spike.capture.json",
            "training.md", "training.json", "training.xml", "training-passing.zip",
            "holdout.md", "holdout.json", "holdout.xml", "holdout-passing.zip", "winner-review.md", "winner-review.json",
            "winner.patch",
        })
        training = json.loads((saved / "training.json").read_bytes())
        trained = [row for row in training["candidates"] if row["passed"]]
        self.assertEqual([row["name"] for row in trained], [IMMEDIATE, DELAYED])
        holdout = json.loads((saved / "holdout.json").read_bytes())
        self.assertEqual([row["name"] for row in holdout["candidates"] if row["passed"]], [DELAYED])
        self.assertEqual(holdout["candidate_archive"]["candidate_count"], 2)
        for stage, expected in (("training", (72, 16)), ("holdout", (6, 2))):
            cases = ElementTree.parse(saved / f"{stage}.xml").findall(".//testcase")
            self.assertEqual((len(cases), sum(case.find("failure") is not None for case in cases)), expected)

        archive = "training-passing.zip"
        explained = self.cli("export-candidate", archive, "--candidate", DELAYED, "--explain", "--format", "json",
                             cwd=saved)
        self.assertEqual(explained.returncode, 0, explained.stderr)
        self.assertEqual(json.loads(explained.stdout), trained[1]["comparison"])
        self.assertEqual([f["path"] for f in trained[1]["comparison"]["fixtures"]], ["queue.test.yml", "recovery.test.yml"])

        reports = ("holdout.md", "holdout.json", "holdout.xml", "holdout-passing.zip")
        expected_reports = {name: (saved / name).read_bytes() for name in reports}
        moved = self.root / "new spike review"
        moved.mkdir()
        for name in (archive, "baseline.rules.yml", "spike.test.yml", "spike.capture.json"):
            (saved / name).rename(moved / name)
        shutil.rmtree(saved)
        replay = self.cli(
            "compare-candidates", "spike.test.yml", "--capture-summary", "spike.capture.json",
            "--before", "baseline.rules.yml", "--from-passing", archive, "--promtool", PROMTOOL,
            "--export-passing", "holdout-passing.zip", "--include-evidence", "--include-baseline",
            "--json-report", "holdout.json", "--junit-report", "holdout.xml", cwd=moved,
        )
        self.assertEqual(replay.returncode, 1, replay.stderr)
        self.assertEqual(replay.stdout, expected_reports.pop("holdout.md"))
        for name, content in expected_reports.items():
            self.assertEqual((moved / name).read_bytes(), content)
        explained = self.cli("export-candidate", "holdout-passing.zip", "--explain", "--format", "json", cwd=moved)
        self.assertEqual(explained.returncode, 0, explained.stderr)
        evidence = json.loads(explained.stdout)
        self.assertEqual(evidence, holdout["candidates"][1]["comparison"])
        self.assertEqual([f["path"] for f in evidence["fixtures"]], ["spike.test.yml"])
        self.assertEqual(evidence["summary"]["after"], {"matched": 3, "total": 3})
        self.assertNotIn("timeline_policy", evidence)
        self.assertEqual(list(self.scratch.iterdir()), [])

    @unittest.skipUnless(HAS_SWEEP, "promtool and PyYAML are required to create the two passing-rule archives")
    def test_saved_winner_review_identifies_the_same_rules_and_distinct_incidents(self):
        demo = self.cli("demo", "--holdout", "--output-dir", "published")
        self.assertEqual(demo.returncode, 0, demo.stderr)
        self.assertIn(b"winner-review.md", demo.stdout)
        self.assertIn(b"winner-review.json", demo.stdout)
        saved = self.root / "published"
        docs = {"markdown": (saved / "winner-review.md").read_bytes(), "json": (saved / "winner-review.json").read_bytes()}
        review = json.loads(docs["json"])
        self.assertEqual(review["candidate"], DELAYED)
        self.assertEqual(review["fixture_overlap"], {"status": "distinct", "shared_sha256": [], "unverified_count": 0})
        self.assertEqual([(stage["archive"], stage["gate"]) for stage in review["stages"]],
                         [("training-passing.zip", "strict"), ("holdout-passing.zip", "strict")])

        expected_stages = (("training", 6, ["queue.test.yml", "recovery.test.yml"]), ("holdout", 3, ["spike.test.yml"]))
        for stage, (stem, count, fixtures) in zip(review["stages"], expected_stages, strict=True):
            machine = json.loads((saved / f"{stem}.json").read_bytes())
            candidate, = [row for row in machine["candidates"] if row["name"] == DELAYED]
            self.assertTrue(candidate["passed"])
            self.assertEqual(stage["comparison"], candidate["comparison"])
            self.assertEqual(stage["comparison"]["summary"]["after"], {"matched": count, "total": count})
            self.assertEqual([fixture["path"] for fixture in stage["comparison"]["fixtures"]], fixtures)
            for fmt in ("markdown", "json"):
                evidence = self.cli("export-candidate", stage["archive"], "--candidate", DELAYED,
                                    "--explain", "--format", fmt, cwd=saved)
                self.assertEqual(evidence.returncode, 0, evidence.stderr)
                self.assertEqual(stage["evidence_sha256"][fmt], hashlib.sha256(evidence.stdout).hexdigest())

        extracted = self.root / "verified rules"
        result = self.cli("export-candidate", "holdout-passing.zip", "--output-dir", extracted, cwd=saved)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(review["rule_sha256"], [hashlib.sha256((extracted / "rules-1.yml").read_bytes()).hexdigest()])
        for archive in ("training-passing.zip", "holdout-passing.zip"):
            (saved / archive).rename(self.root / archive)
        shutil.rmtree(saved)
        for fmt, document in docs.items():
            regenerated = self.cli("export-candidate", "holdout-passing.zip", "--explain",
                                   "--also-passed", "training-passing.zip", "--format", fmt,
                                   promtool=self.root / "absent-engine")
            self.assertEqual(regenerated.returncode, 0, regenerated.stderr)
            self.assertEqual(regenerated.stdout, document)

    @unittest.skipUnless(HAS_SWEEP and shutil.which("git"), "promtool, PyYAML and git are required for patch application")
    def test_winner_patch_recreates_the_archive_rules_from_the_holdout_baseline(self):
        demo = self.cli("demo", "--holdout", "--output-dir", "published")
        self.assertEqual(demo.returncode, 0, demo.stderr)
        self.assertIn(b"winner.patch", demo.stdout)
        saved = self.root / "published"
        contents = (saved / "winner.patch").read_bytes()
        self.assertIn(b"--- a/rules-1.yml", contents)
        self.assertIn(b"+++ b/rules-1.yml", contents)
        for stage, version in (("training", 2), ("holdout", 3)):
            archive = f"{stage}-passing.zip"
            with ZipFile(saved / archive) as source:
                manifest = json.loads(source.read("manifest.json"))
            self.assertEqual(manifest["schema_version"], version)
            if stage == "holdout":
                baseline = (saved / "baseline.rules.yml").read_bytes()
                self.assertEqual(manifest["baseline_rules"], [hashlib.sha256(baseline).hexdigest()])
            diff = self.cli("export-candidate", archive, "--candidate", DELAYED, "--diff",
                            "--against", "baseline.rules.yml", cwd=saved, promtool=self.root / "absent-engine")
            self.assertEqual(diff.returncode, 0, diff.stderr)
            self.assertEqual(diff.stdout, contents)

        patched = self.root / "patch workspace"
        patched.mkdir()
        shutil.copyfile(saved / "baseline.rules.yml", patched / "rules-1.yml")
        archive = self.root / "standalone.zip"
        (saved / "holdout-passing.zip").rename(archive)
        shutil.rmtree(saved)
        diff = self.cli("export-candidate", archive, "--diff", promtool=self.root / "absent-engine")
        self.assertEqual(diff.returncode, 0, diff.stderr)
        self.assertEqual(diff.stdout, contents)
        applied = subprocess.run(["git", "apply", "-p1", "-"], cwd=patched, input=contents, capture_output=True)
        self.assertEqual(applied.returncode, 0, applied.stderr)
        selected = self.root / "selected"
        exported = self.cli("export-candidate", archive, "--output-dir", selected, promtool=self.root / "absent-engine")
        self.assertEqual(exported.returncode, 0, exported.stderr)
        self.assertEqual((patched / "rules-1.yml").read_bytes(), (selected / "rules-1.yml").read_bytes())

    def test_fixed_demo_rejects_extra_modes_and_parameters_before_engine_lookup(self):
        for options in (["--candidate-for=2m"], ["--recovery"], ["--flapping"], ["--sweep"],
                        ["--for=1m"], ["--keep-firing-for=1m"], ["--save-passing"], ["--include-evidence"]):
            with self.subTest(options=options):
                demo = self.cli("demo", "--holdout", *options, "--output-dir", "unpublished",
                                "--promtool", "absent-promtool")
                self.assertEqual(demo.returncode, 2)
                self.assertFalse(demo.stdout)
                self.assertNotIn(b"promtool executable not found", demo.stderr)
                self.assertFalse((self.root / "unpublished").exists())

    def test_failure_building_winner_json_or_patch_leaves_the_destination_unpublished(self):
        destination = self.root / "unpublished"

        for failed_output, calls in (("json", 2), ("--diff", 3)):
            def export(workspace, args, *, stdout):
                self.assertEqual(args[:2], ["export-candidate", "holdout-passing.zip"])
                if args[-1] == failed_output:
                    return subprocess.CompletedProcess(args, 2)
                stdout.write(b"completed output\n")
                return subprocess.CompletedProcess(args, 0)

            with (
                self.subTest(failed_output=failed_output),
                patch("incident_to_promtool_demo.holdout.prepare_queue_traces",
                      return_value=([], ["train.yml", "spike.yml"], ["train.json", "spike.json"])),
                patch("incident_to_promtool_demo.holdout.compare_stage", return_value={"candidates": []}),
                patch("incident_to_promtool_demo.holdout.run_demo_cli", side_effect=export) as invoked,
            ):
                self.assertEqual(run_holdout_demo(self.scratch, "unused", destination), 2)
                self.assertEqual(invoked.call_count, calls)
                self.assertFalse(destination.exists())

    def test_summary_uses_observed_counts_and_firing_offsets(self):
        candidates = []
        for name, offsets in (("quiet", []), ("once", [17_000]), ("three times", [181_000, 60_000, 120_000])):
            changes = [{"offset_ms": offset, "after_diagnostic": "unexpected firing"} for offset in offsets]
            changes.append({"offset_ms": 0, "after_diagnostic": None})
            candidates.append({"name": name, "passed": not offsets, "comparison": {
                "summary": {"after": {"matched": 4 - len(offsets), "total": 4}}, "fixtures": [{"changes": changes}],
            }})
        training = {"candidates": [{"passed": True}] * 3 + [{"passed": False}]}
        summary = holdout_summary(training, {"candidates": candidates})
        self.assertIn("4 settings tested → 3 passed both training incidents → 1 passed", summary)
        self.assertIn("`quiet` | 4/4 | Stayed quiet at every checkpoint.", summary)
        self.assertIn("`once` | 3/4 | Unexpected firing at 17s.", summary)
        self.assertIn("`three times` | 1/4 | Unexpected firing at 1m, 2m, 181s.", summary)

    @unittest.skipUnless(HAS_SWEEP, "promtool and PyYAML are required to complete the training stage")
    def test_engine_error_in_second_stage_does_not_export_a_partial_demo(self):
        engine = self.root / "fail on spike"
        engine.write_text(
            f"#!{sys.executable}\nimport os, sys\nfrom pathlib import Path\n"
            "if len(sys.argv[4:]) == 1:\n"
            "    sys.exit('holdout engine failure')\n"
            f"os.execv({str(PROMTOOL)!r}, [{str(PROMTOOL)!r}, *sys.argv[1:]])\n",
            encoding="utf-8",
        )
        engine.chmod(0o755)
        demo = self.cli("demo", "--holdout", "--output-dir", "unpublished", promtool=engine)
        self.assertEqual(demo.returncode, 2)
        self.assertIn(b"holdout engine failure", demo.stderr)
        self.assertFalse(demo.stdout)
        self.assertFalse((self.root / "unpublished").exists())
        self.assertEqual(list(self.scratch.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
