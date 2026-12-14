import hashlib
from html import unescape
import importlib.util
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
from fixture_inputs import InputInventory


CLI = Path(__file__).resolve().parents[1] / "incident_to_promtool.py"
DEMO = CLI.parent / "demo"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))
RULES = [b"# recording group\r\ngroups: []\r\n", b"# alert group\ngroups: []\n"]
CANDIDATE = "결제 / canary"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def comparison(fixtures, gate):
    count = {"matched": len(fixtures), "total": len(fixtures)}
    rows = []
    for path, digest in fixtures:
        row = {"path": path, "before": {"matched": 1, "total": 1},
               "after": {"matched": 1, "total": 1}, "changes": []}
        if digest is not None:
            row["sha256"] = digest
        rows.append(row)
    return {
        "schema_version": 1, "commits": None, "gate": {"mode": gate, "passed": True},
        "summary": {"before": count, "after": count, "newly_failed": 0, "fixed": 0, "still_failing": 0},
        "fixtures": rows,
    }


class CrossArchiveReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def cli(self, archive, *args, status=0):
        result = subprocess.run(
            [sys.executable, "-S", CLI, "export-candidate", archive, *args], cwd=self.root,
            env={**os.environ, "PATH": "", "PYTHONPATH": "", "PROMTOOL": ""}, capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode, status, result.stderr.decode(errors="replace"))
        if status:
            self.assertEqual(result.stdout, b"")
        return result.stdout

    def write_archive(self, name, *, fixtures=(("incident.yml", None),), gate="strict", candidate=CANDIDATE,
                      rules=RULES, extra=False, version=2, json_bytes=None):
        report = comparison(fixtures, gate)
        docs = {
            "markdown": f"# 기록 {name}\r\n".encode(),
            "json": json.dumps(report, ensure_ascii=False, indent=2).encode() if json_bytes is None else json_bytes,
        }
        with ZipFile(self.root / name, "w") as archive:
            writer = PassingRulesWriter(archive, include_evidence=version == 2)
            for selected in ((candidate, "another name") if extra else (candidate,)):
                writer.add(selected, rules, evidence=docs if version == 2 else None)
            writer.finish(gate)
        return report, docs

    @unittest.skipUnless(PROMTOOL and importlib.util.find_spec("yaml"), "holdout demo needs promtool and PyYAML")
    def test_real_training_and_holdout_reviews_remain_readable_with_only_the_two_archives(self):
        artifacts = self.root / "completed demo"
        run = subprocess.run([sys.executable, CLI, "demo", "--holdout", "--promtool", PROMTOOL,
                              "--output-dir", artifacts], cwd=self.root, capture_output=True, timeout=40)
        self.assertEqual(run.returncode, 0, run.stderr)
        candidate = "for=1m, keep_firing_for=1m"
        stages = []
        for stage in ("training", "holdout"):
            batch = json.loads((artifacts / f"{stage}.json").read_bytes())
            ordinary, = [r["comparison"] for r in batch["candidates"] if r["name"] == candidate and r["passed"]]
            name = f"{stage}-passing.zip"
            (artifacts / name).rename(self.root / name)
            with ZipFile(self.root / name) as archive:
                manifest = json.loads(archive.read("manifest.json"))
                row, = [r for r in manifest["candidates"] if r["name"] == candidate]
            stages.append({"archive": name, "gate": manifest["gate"], "evidence_sha256": row["evidence"],
                           "comparison": ordinary})
        shutil.rmtree(artifacts)
        first, last = (stage["archive"] for stage in stages)
        args = ["--explain", "--also-passed", first]
        actual = json.loads(self.cli(last, *args, "--format=json"))
        self.assertEqual(actual["schema_version"], 1)
        self.assertEqual(actual["candidate"], candidate)
        self.assertEqual(actual["rule_sha256"], row["rules"])
        self.assertEqual(actual["stages"], stages)
        self.assertEqual(actual["fixture_overlap"], {
            "status": "distinct", "shared_sha256": [], "unverified_count": 0,
        })
        markdown = unescape(self.cli(last, *args).decode())
        self.assertLess(markdown.index(first), markdown.index(last))
        for text in (candidate, "queue.test.yml", "recovery.test.yml", "spike.test.yml"):
            self.assertIn(text, markdown)
        self.assertCountEqual([p.name for p in self.root.iterdir()], [first, last])

    def test_review_checks_recorded_alert_coverage_even_without_yaml_or_promtool(self):
        self.write_archive("first.zip")
        report = comparison([("incident.yml", None)], "strict")
        check = {
            "alertname": "Queue|<alert>", "rule_count": 1, "checkpoints": 1,
            "positive_checkpoints": 1, "fixtures": ["incident.yml"], "status": "covered",
        }
        coverage = {"mode": "positive", "passed": True, "checks": [check]}
        report["alert_coverage"] = coverage
        args = ["last.zip", "--explain", "--also-passed", "first.zip"]
        self.write_archive("last.zip", json_bytes=json.dumps(report).encode())
        markdown = self.cli(*args).decode()
        self.assertIn("### Alert coverage", markdown)
        self.assertNotIn(check["alertname"], markdown)
        self.assertIn(check["alertname"], unescape(markdown))
        invalid = [
            {"mode": "unknown"}, {"passed": False}, {"checks": []}, {"checks": [check, check]},
            *({"checks": [{**check, **edit}]} for edit in (
                {"rule_count": 0}, {"rule_count": True}, {"checkpoints": 2}, {"status": "no_positive"},
                {"positive_checkpoints": 0}, {"positive_checkpoints": 2}, {"fixtures": ["other.yml"]},
            )),
        ]
        for edit in invalid:
            with self.subTest(edit=edit):
                report["alert_coverage"] = {**coverage, **edit}
                self.write_archive("last.zip", json_bytes=json.dumps(report).encode())
                self.cli(*args, status=2)

    def test_review_distinguishes_scopes_and_rejects_duplicate_or_invalid_labels(self):
        fixtures = [("incident.yml", None)]
        report = comparison(fixtures, "strict")
        check = {
            "fixture_path": "incident.yml", "alertname": "Queue", "start_offset_ms": 0, "end_offset_ms": 60_000,
            "groups": [{"group": 1, "after": {"first_firing_offset_ms": 60_000}}],
            "deadline_gate": {
                "mode": "fire-by", "fire_by_ms": 60_000, "passed": True, "checked_groups": 1,
                "groups": [{"group": 1, "status": "passed", "after_first_firing_offset_ms": 60_000}],
            },
        }
        west = {"region": "west", "tenant": "a|b"}
        east = {**west, "region": "east"}
        checks = [{**check, "match_labels": labels} for labels in (west, east)]
        report["timeline_policy"] = {"passed": True, "checks": checks}
        self.write_archive("first.zip", fixtures=fixtures)
        args = ["last.zip", "--explain", "--also-passed", "first.zip"]
        self.write_archive("last.zip", json_bytes=json.dumps(report).encode())
        review = self.cli(*args).decode()
        self.assertIn("Policy 2/2 checks passed", review)
        self.assertNotIn("a|b", review)
        for region in ("west", "east"):
            self.assertIn(f'Queue{{region="{region}",tenant="a|b"}}', unescape(review))
        for invalid in (None, {}, {"region": []}, dict(reversed(list(west.items())))):
            with self.subTest(invalid=invalid):
                checks[1]["match_labels"] = invalid
                self.write_archive("last.zip", json_bytes=json.dumps(report).encode())
                self.cli(*args, status=2)

    def test_quiet_gate_must_cover_all_groups_and_agree_with_firing_intervals(self):
        report = comparison([("incident.yml", None)], "strict")
        before = {"first_firing_offset_ms": 0, "firing_ticks": 3,
                  "firing_intervals": [{"start_offset_ms": 0, "end_offset_ms": 120_000}]}
        after = {"first_firing_offset_ms": 120_000, "firing_ticks": 1,
                 "firing_intervals": [{"start_offset_ms": 120_000, "end_offset_ms": 120_000}]}
        row = {"group": 1, "status": "passed", "before_first_firing_offset_ms": 0, "before_firing_ticks": 2,
               "after_first_firing_offset_ms": None, "after_firing_ticks": 0}
        gate = {"mode": "quiet-through", "quiet_through_ms": 60_000, "passed": True, "checked_groups": 1,
                "groups": [row]}
        group = {"group": 1, "before": before, "after": after}
        check = {"fixture_path": "incident.yml", "alertname": "Queue", "start_offset_ms": 0,
                 "evaluation_interval_ms": 60_000, "end_offset_ms": 120_000, "groups": [group], "quiet_gate": gate}
        report["timeline_policy"] = {"passed": True, "checks": [check]}
        self.write_archive("first.zip")
        args = ["last.zip", "--explain", "--also-passed", "first.zip"]
        self.write_archive("last.zip", json_bytes=json.dumps(report).encode())
        self.assertIn(b"Quiet through 60s", self.cli(*args))
        fired = {**row, "after_firing_ticks": 2, "after_first_firing_offset_ms": 0}
        impossible = {"mode": "fire-by", "fire_by_ms": 61_000, "passed": True, "checked_groups": 1,
                      "groups": [{"group": 1, "status": "passed", "after_first_firing_offset_ms": 61_000}]}
        false_delay = {"mode": "max-delay", "max_delay_ms": 0, "passed": True, "checked_groups": 1,
                       "groups": [{"group": 1, "status": "passed", "first_firing_delta_ms": 0}]}
        split = {**before, "firing_intervals": [{"start_offset_ms": 0, "end_offset_ms": 60_000},
                                                 {"start_offset_ms": 120_000, "end_offset_ms": 120_000}]}
        for invalid in (
            {"groups": [{**group, "before": split}]},
            {"groups": [group, {**group, "group": 2}]},
            {"deadline_gate": impossible},
            {"gate": false_delay},
            {"quiet_gate": {**gate, "quiet_through_ms": 180_000}},
            {"quiet_gate": {**gate, "groups": [{**row, "before_firing_ticks": 1}]}},
            {"quiet_gate": {**gate, "groups": [{**row, "after_first_firing_offset_ms": 0}]}},
            {"groups": [{**group, "after": before}]},
            {"groups": [{**group, "after": before}], "quiet_gate": {**gate, "groups": [fired]}},
        ):
            with self.subTest(invalid=invalid):
                report["timeline_policy"]["checks"] = [{**check, **invalid}]
                self.write_archive("last.zip", json_bytes=json.dumps(report).encode())
                self.cli(*args, status=2)

    def test_instance_gate_reconciles_peaks_with_every_group_and_rejects_hidden_excess(self):
        report = comparison([("incident.yml", None)], "strict")
        before = {"first_firing_offset_ms": 0, "firing_ticks": 2, "firing_intervals": [
            {"start_offset_ms": 0, "end_offset_ms": 0}, {"start_offset_ms": 120_000, "end_offset_ms": 120_000},
        ]}
        after = {"first_firing_offset_ms": 60_000, "firing_ticks": 2,
                 "firing_intervals": [{"start_offset_ms": 60_000, "end_offset_ms": 120_000}]}
        group = {"group": 1, "before": before, "after": after}
        row = {"group": 1, "status": "passed", "before_peak": 3, "before_peak_offset_ms": 120_000,
               "after_peak": 1, "after_peak_offset_ms": 60_000, "excess_ticks": 0,
               "first_excess_count": None, "first_excess_offset_ms": None}
        gate = {"mode": "max-firing-instances", "max_firing_instances": 1, "passed": True,
                "checked_groups": 1, "groups": [row]}
        check = {"fixture_path": "incident.yml", "alertname": "Queue", "start_offset_ms": 0,
                 "evaluation_interval_ms": 60_000, "end_offset_ms": 120_000, "groups": [group], "instance_gate": gate}
        report["timeline"] = check
        self.write_archive("first.zip")
        args = ["last.zip", "--explain", "--also-passed", "first.zip"]
        self.write_archive("last.zip", json_bytes=json.dumps(report).encode())
        markdown = self.cli(*args).decode()
        self.assertIn("Max firing instances 1", markdown)
        self.assertIn("peak firing instances 1 at 60s", markdown)
        quiet = {"first_firing_offset_ms": None, "firing_ticks": 0, "firing_intervals": []}
        for invalid in (
            {"groups": [group, {**group, "group": 2}]}, {"groups": [{**group, "before": quiet}]},
            {"start_offset_ms": 60_000}, {"groups": [{**group, "after": {**after, "firing_ticks": 1}}]},
            {"instance_gate": {**gate, "max_firing_instances": True}},
            *({"instance_gate": {**gate, "groups": [{**row, **edit}]}} for edit in (
                {"after_peak": 2}, {"after_peak": True}, {"after_peak": 0, "after_peak_offset_ms": None},
                {"after_peak_offset_ms": 120_000}, {"before_peak_offset_ms": 60_000}, {"before_peak_offset_ms": 1},
                {"excess_ticks": 1}, {"first_excess_count": 3}, {"first_excess_offset_ms": 0},
            )),
        ):
            with self.subTest(invalid=invalid):
                report["timeline"] = {**check, **invalid}
                self.write_archive("last.zip", json_bytes=json.dumps(report).encode())
                self.cli(*args, status=2)

    def test_distinct_instances_must_agree_with_label_scope_firing_ticks_and_peaks(self):
        report = comparison([("incident.yml", None)], "strict")
        fired = {"first_firing_offset_ms": 0, "firing_ticks": 2,
                 "firing_intervals": [{"start_offset_ms": 0, "end_offset_ms": 60_000}]}
        group = {"group": 1, "before": fired, "after": fired}
        row = {"group": 1, "status": "passed", "before_distinct": 3, "after_distinct": 2,
               "before_varying_labels": ["pod"], "after_varying_labels": ["pod", "worker|<name>"],
               "first_excess_count": None, "first_excess_offset_ms": None}
        gate = {"mode": "max-distinct-instances", "max_distinct_instances": 2, "passed": True,
                "checked_groups": 1, "groups": [row]}
        peak = {"group": 1, "status": "passed", "before_peak": 3, "before_peak_offset_ms": 0,
                "after_peak": 1, "after_peak_offset_ms": 0, "excess_ticks": 0,
                "first_excess_count": None, "first_excess_offset_ms": None}
        check = {"fixture_path": "incident.yml", "alertname": "Queue", "match_labels": {"region": "west"},
                 "start_offset_ms": 0, "end_offset_ms": 60_000, "evaluation_interval_ms": 60_000, "groups": [group],
                 "instance_gate": {"mode": "max-firing-instances", "max_firing_instances": 1,
                                   "passed": True, "checked_groups": 1, "groups": [peak]},
                 "distinct_instance_gate": gate}
        report["timeline"] = check
        self.write_archive("first.zip")
        args = ["last.zip", "--explain", "--also-passed", "first.zip"]
        self.write_archive("last.zip", json_bytes=json.dumps(report).encode())
        markdown = self.cli(*args).decode()
        self.assertIn("Max distinct instances 2", markdown)
        self.assertIn("distinct firing instances 2", markdown)
        self.assertNotIn("worker|<name>", markdown)
        self.assertIn("worker|<name>", unescape(markdown))
        invalid_rows = [
            {"before_distinct": 2}, {"before_distinct": 7}, {"after_distinct": True},
            {"first_excess_count": 3}, {"first_excess_offset_ms": 0},
            {"after_distinct": 0, "after_varying_labels": []}, {"after_distinct": 1},
        ]
        invalid_rows.extend({"after_varying_labels": labels} for labels in (
            [], None, ["pod", "pod"], ["zone", "pod"], ["alertname"], ["region"], [1], [""], ["\ud800"],
        ))
        for edit in (
            {"max_distinct_instances": 1}, {"max_distinct_instances": True},
            # Three identities are impossible at a peak of one over two firing ticks.
            {"max_distinct_instances": 3, "groups": [{**row, "after_distinct": 3}]},
            *({"groups": [{**row, **changes}]} for changes in invalid_rows),
        ):
            with self.subTest(edit=edit):
                report["timeline"] = {**check, "distinct_instance_gate": {**gate, **edit}}
                self.write_archive("last.zip", json_bytes=json.dumps(report).encode())
                self.cli(*args, status=2)

    def test_repeated_earlier_archives_preserve_cli_order_and_duplicate_rule_slots(self):
        archives = ["z-first.zip", "a-second.zip", "final.zip"]
        rules = [RULES[0], RULES[1], RULES[0]]
        expected = []
        shared = sha(b"only these two earlier runs used this fixture")
        for index, name in enumerate(archives):
            gate = "regressions" if index == 1 else "strict"
            digest = shared if index < 2 else sha(b"held-out fixture")
            report, docs = self.write_archive(name, rules=rules, fixtures=[("shared label", digest)],
                                              gate=gate, extra=index != 2)
            expected.append({"archive": name, "gate": gate, "evidence_sha256": {k: sha(v) for k, v in docs.items()},
                             "comparison": report})
        first, second, final = archives
        args = ["--explain", "--also-passed", first, "--also-passed", second]
        result = json.loads(self.cli(final, *args, "--format=json"))
        self.assertEqual(result["rule_sha256"], [sha(value) for value in rules])
        self.assertEqual(result["stages"], expected)
        self.assertEqual(result["fixture_overlap"], {
            "status": "overlap", "shared_sha256": [shared], "unverified_count": 0,
        })
        for fmt, data in docs.items():
            self.assertEqual(self.cli(final, "--explain", "--format", fmt), data)

    @unittest.skipUnless(os.name == "posix" and os.fsdecode(b"\xff") == "\udcff", "needs POSIX surrogateescape paths")
    def test_archive_path_with_undecodable_bytes_round_trips_in_json_and_is_printable_in_markdown(self):
        self.write_archive("early.zip")
        self.write_archive("final.zip")
        raw_name = b"early-\xff.zip"
        (self.root / "early.zip").rename(self.root / os.fsdecode(raw_name))
        args = ["--explain", "--also-passed", raw_name]
        review = json.loads(self.cli("final.zip", *args, "--format=json").decode("utf-8"))
        self.assertEqual(os.fsencode(review["stages"][0]["archive"]), raw_name)
        markdown = unescape(self.cli("final.zip", *args).decode("utf-8"))
        self.assertIn(r"early-\udcff.zip", markdown)

    def test_overlap_uses_fixtures_across_stages_and_identifies_missing_hashes(self):
        a, b = sha(b"a"), sha(b"b")
        cases = [
            ([a, a], [b], "distinct", [], 0),
            ([None, a], [b, None], "unknown", [], 2),
            ([a, None, b], [a, b, a], "overlap", [a, b], 1),
        ]
        for early, late, status, shared, unverified in cases:
            with self.subTest(status=status):
                for name, hashes in (("first.zip", early), ("last.zip", late)):
                    fixtures = [(f"fixture-{i}.yml", digest) for i, digest in enumerate(hashes)]
                    self.write_archive(name, fixtures=fixtures)
                output = self.cli("last.zip", "--explain", "--also-passed", "first.zip", "--format=json")
                combined = json.loads(output)
                overlap = combined["fixture_overlap"]
                self.assertEqual(overlap["status"], status)
                self.assertCountEqual(overlap["shared_sha256"], shared)
                self.assertEqual(overlap["unverified_count"], unverified)

    def test_verified_input_inventory_supplies_digest_for_fixture_without_capture_summary(self):
        shared = sha(b"same fixture with a different filename")
        self.write_archive("first.zip", fixtures=[("old.test.yml", shared)])
        report = comparison([("moved.test.yml", None)], "strict")
        inventory = InputInventory()
        inventory.add("fixture", "moved.test.yml", shared)
        report.update(fixture_inputs=inventory.files, fixture_inputs_sha256=inventory.sha256())
        self.write_archive("last.zip", json_bytes=json.dumps(report).encode())
        args = ["--explain", "--also-passed", "first.zip", "--format=json"]
        output = json.loads(self.cli("last.zip", *args))
        self.assertEqual(output["fixture_overlap"], {
            "status": "overlap", "shared_sha256": [shared], "unverified_count": 0,
        })
        for invalid in (
            {**report, "fixture_inputs_sha256": sha(b"wrong")},
            {**report, "fixture_inputs": [{**inventory.files[0], "path": "different fixture"}]},
        ):
            with self.subTest(invalid=invalid):
                self.write_archive("invalid.zip", json_bytes=json.dumps(invalid).encode())
                self.cli("invalid.zip", *args, status=2)

    def test_explicit_names_and_versions_and_argument_modes(self):
        self.write_archive("final.zip", extra=True)
        self.write_archive("earlier.zip")
        args = ["--also-passed", "earlier.zip"]
        for mode in (["--explain"], ["--list"], ["--output-dir", "unpublished"],
                     ["--explain", "--candidate", "absent"], ["--explain", "--candidate", "another name"]):
            with self.subTest(mode=mode):
                self.cli("final.zip", *args, *mode, status=2)
        self.assertFalse((self.root / "unpublished").exists())
        self.cli("final.zip", *args, "--explain", "--candidate", CANDIDATE)
        self.write_archive("legacy.zip", version=1)
        for primary, previous in (("legacy.zip", "earlier.zip"), ("earlier.zip", "legacy.zip")):
            with self.subTest(primary=primary):
                self.cli(primary, "--explain", "--also-passed", previous, status=2)

    def test_identical_name_with_changed_reordered_or_different_duplicate_rules_is_rejected(self):
        self.write_archive("final.zip", rules=[RULES[0], RULES[1], RULES[0]])
        for rules in ([RULES[0], RULES[0], RULES[1]], [RULES[0], RULES[1]], [RULES[0], RULES[1] + b"\n", RULES[0]]):
            with self.subTest(rules=rules):
                self.write_archive("earlier.zip", rules=rules)
                self.cli("final.zip", "--explain", "--also-passed", "earlier.zip", status=2)

    def test_each_rule_and_both_evidence_members_are_checked_before_any_output(self):
        self.write_archive("good.zip")
        with ZipFile(self.root / "good.zip") as archive:
            members = {name: archive.read(name) for name in archive.namelist()}
        for member in (name for name in members if name != "manifest.json"):
            with self.subTest(member=member):
                with ZipFile(self.root / "damaged.zip", "w") as archive:
                    for name, content in members.items():
                        archive.writestr(name, content + (b"\n" if name == member else b""))
                for primary, earlier in (("damaged.zip", "good.zip"), ("good.zip", "damaged.zip")):
                    # Request the other format to ensure the unprinted evidence is also verified.
                    fmt = "markdown" if member.endswith(".json") else "json"
                    self.cli(primary, "--also-passed", earlier, "--explain", "--format", fmt, status=2)
        report = comparison([("example.yml", None)], "strict")
        report["gate"]["passed"] = False
        for raw in (b"truncated {", json.dumps(report).encode()):
            with self.subTest(json_bytes=raw):
                self.write_archive("bad-report.zip", json_bytes=raw)
                self.cli("good.zip", "--explain", "--also-passed", "bad-report.zip", status=2)

    @unittest.skipUnless(PROMTOOL, "promtool is required to produce a regressions-passed timing report")
    def test_contradictory_change_or_gate_mode_rejected_even_with_a_valid_evidence_checksum(self):
        fixture = "payment.test.yml"
        rules = DEMO / "before.rules.yml"
        for args in (
            [DEMO / "demo.json", "--matrix", DEMO / "incident.matrix.json", "--output", fixture],
            ["compare-candidates", fixture, "--before", rules, "--candidate", CANDIDATE, rules,
             "--gate=regressions", "--timeline-alertname=PaymentErrorsHigh", "--timeline-end=10m",
             "--timeline-max-delay=0s", "--export-passing", "genuine.zip", "--include-evidence", "--promtool", PROMTOOL],
        ):
            run = subprocess.run([sys.executable, CLI, *args], cwd=self.root, capture_output=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stderr)
        original = self.cli("genuine.zip", "--explain", "--format=json")
        markdown = self.cli("genuine.zip", "--explain")
        report = json.loads(original)
        change, = report["fixtures"][0]["changes"]
        self.assertEqual(change["change"], "still_failing")
        self.assertEqual(report["timeline"]["gate"]["mode"], "max-delay")
        shutil.copyfile(self.root / "genuine.zip", self.root / "earlier.zip")
        args = ["--explain", "--also-passed", "earlier.zip"]
        self.cli("genuine.zip", *args)
        for fault in ("checkpoint change", "timing gate mode"):
            with self.subTest(fault=fault):
                modified = json.loads(original)
                if fault == "checkpoint change":
                    modified["fixtures"][0]["changes"][0]["change"] = "newly_failed"
                else:
                    modified["timeline"]["gate"]["mode"] = "min-delay"
                with ZipFile(self.root / "earlier.zip", "w") as archive:
                    writer = PassingRulesWriter(archive, include_evidence=True)
                    writer.add(CANDIDATE, [rules.read_bytes()],
                               evidence={"markdown": markdown, "json": json.dumps(modified).encode()})
                    writer.finish("regressions")
                self.cli("genuine.zip", *args, status=2)
