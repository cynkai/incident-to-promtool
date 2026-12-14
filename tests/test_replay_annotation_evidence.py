from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from urllib.parse import unquote

from incident_to_promtool import (
    BUNDLE_FIXTURE, CapturedSeries, CoveragePolicy, ReplayFixture, TimelineReplay,
    build_comparison_report, build_coverage_report, build_timeline_report,
)
# The Action entry point also makes these sibling script modules importable.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
try:
    from replay_annotations import emit_replay_annotations
finally:
    sys.path.pop(0)


BUNDLE = "captures/payments!north.zip"
MEMBER = f"{BUNDLE}!{BUNDLE_FIXTURE}"
PLAIN = "captures/payments!north.test.yml"
ALERT = "PaymentLag"


def comparison(before=(), after=(), mode="strict", path=PLAIN):
    keys = {(name, offset) for _, name, offset in (*before, *after)}
    fixture = ReplayFixture(path, {}, [keys], None, None)
    baseline = {key: f"original mismatch for {key[1]}" for key in before}
    candidate = {key: f"proposed mismatch for {key[1]}" for key in after}
    revisions = ("0" * 40, "1" * 40) if path == MEMBER else None
    result = build_comparison_report([fixture], [baseline], [candidate], revisions, mode, None)
    if path == MEMBER:
        result["bundle"] = {"path": BUNDLE, "rule_files": ["rules/rules-1.yml"]}
    return result


def timing(before, after, *, deadline=None, path=PLAIN):
    fixture = ReplayFixture(path, {}, [], None, None)
    timeline = TimelineReplay(fixture, fixture, [7], 1000, 61, ALERT, 0, 60_000, 4000,
                              deadline, {7} if deadline is not None else set())
    baseline = [] if before is None else [(1, ALERT, before)]
    candidate = [] if after is None else [(1, ALERT, after)]
    return build_timeline_report(timeline, baseline, candidate)


@unittest.skipUnless(shutil.which("git"), "Git is required for checkout-relative file annotations")
class ReplayAnnotationEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        workspace = tempfile.TemporaryDirectory()
        cls.addClassCleanup(workspace.cleanup)
        cls.workspace = Path(workspace.name)
        cls.repo = cls.workspace / "checkout"
        subprocess.run(["git", "init", "--quiet", cls.repo], check=True, timeout=15)
        (cls.repo / PLAIN).parent.mkdir()
        (cls.repo / PLAIN).touch()

    def annotations(self, report):
        output = StringIO()
        with redirect_stdout(output):
            emit_replay_annotations(report, self.repo, self.workspace)
        annotations, notices = [], []
        for line in output.getvalue().splitlines():
            if line.startswith("::error "):
                header, message = line[len("::error "):].split("::", 1)
                properties = dict(field.split("=", 1) for field in header.split(","))
                annotations.append((properties["title"], unquote(properties.get("file", "")), unquote(message)))
            else:
                notices.append(line)
        return annotations, notices

    def test_cap_includes_each_blocking_gate_and_archive_path(self):
        failures = [(1, f"Checkpoint{number:02d}", number * 1000) for number in range(12)]
        report = comparison(after=failures, path=MEMBER)
        check = timing(6000, 15_000, deadline=13_000, path=MEMBER)
        check["bundle"] = report["bundle"]
        check["commits"] = report["commits"]
        check["fixture_commit"] = report["commits"]["before"]
        report["timeline_policy"] = {"passed": False, "checks": [check]}
        start = datetime(2025, 1, 1, tzinfo=timezone.utc)
        series = CapturedSeries({"__name__": "signal"}, {0: "1", 30_000: "2"})
        coverage = build_coverage_report({"signal": series}, start, start + timedelta(seconds=30),
                                         CoveragePolicy(10_000, ("missing_metric",)))
        report["bundle_coverage"] = {"passed": False, "checks": [{"path": BUNDLE, "coverage": coverage}]}
        report["alert_coverage"] = {"mode": "referenced", "passed": False, "checks": [
            {"alertname": "Checkpoint00", "status": "missing_rule", "fixtures": [MEMBER]},
        ]}

        entries, notices = self.annotations(report)

        self.assertEqual(len(entries), 10)
        messages = {}
        for title, path, message in entries:
            self.assertEqual(path, "checkout/" + BUNDLE)
            messages.setdefault(title, []).append(message)
        checkpoints = messages["Alert checkpoint failed"]
        self.assertEqual(len(checkpoints), 7)
        for index, message in enumerate(checkpoints):
            self.assertIn(f"Checkpoint{index:02d}", message)
        timing_message, = messages["Alert timing failed"]
        for term in (ALERT, "4s", "6s", "9s", "13s", "15s", "group 7"):
            self.assertIn(term, timing_message.lower() if term == "group 7" else timing_message)
        evidence, = messages["Bundle coverage failed"]
        for term in ("missing_metric", "30s", "10s", "2025-01-01T00:00:30+00:00"):
            self.assertIn(term, evidence)
        alert, = messages["Alert coverage failed"]
        self.assertIn("Missing alert rule for Checkpoint00", alert)
        notice, = notices
        self.assertFalse(notice.startswith("::"))
        self.assertIn("report", notice.lower())

    def test_ten_failures_fit_without_an_omission_notice(self):
        failures = [(1, f"Checkpoint{index}", index * 1000) for index in range(10)]
        entries, notices = self.annotations(comparison(after=failures))
        self.assertEqual(len(entries), 10)
        self.assertEqual(notices, [])

    def test_checkpoint_gate_exposes_only_blocking_candidate_diagnostics(self):
        existing, fixed, new = (1, "Existing", 1000), (1, "Fixed", 2000), (1, "New", 3000)
        for mode, expected in (("strict", ("New", "Existing")), ("regressions", ("New",))):
            with self.subTest(mode=mode):
                entries, _ = self.annotations(comparison([existing, fixed], [existing, new], mode))
                self.assertEqual(len(entries), len(expected))
                for (title, path, message), alert in zip(entries, expected, strict=True):
                    self.assertEqual(title, "Alert checkpoint failed")
                    self.assertEqual(path, "checkout/" + PLAIN)
                    self.assertIn(f"proposed mismatch for {alert}", message)
                    self.assertIn("group 1", message.lower())
        self.assertEqual(self.annotations(comparison([existing], [existing], "regressions")), ([], []))

    def test_timing_annotation_identifies_the_failing_label_scope(self):
        report = comparison()
        report["timeline_policy"] = {"passed": False, "checks": [
            {**timing(1000, 1000), "match_labels": {"region": "west"}},
            {**timing(1000, 10_000), "match_labels": {"region": "east"}},
        ]}
        entries, _ = self.annotations(report)
        (title, path, message), = entries
        self.assertEqual((title, path), ("Alert timing failed", "checkout/" + PLAIN))
        self.assertIn(ALERT + '{region="east"}', message)
        self.assertNotIn("west", message)

    def test_timing_annotation_distinguishes_unobserved_firings(self):
        for before, after, deadline, observed, missing in (
            (None, 12_000, None, "12s", "baseline"),
            (6000, None, 13_000, "6s", "candidate"),
        ):
            with self.subTest(before=before, after=after):
                report = comparison()
                report["timeline"] = timing(before, after, deadline=deadline)
                entries, _ = self.annotations(report)
                (title, path, message), = entries
                self.assertEqual((title, path), ("Alert timing failed", "checkout/" + PLAIN))
                self.assertIn(missing, message.lower())
                self.assertIn("group 7", message.lower())
                self.assertIn("4s", message)
                if deadline is not None:
                    self.assertIn("13s", message)
                self.assertIn(observed, message)
