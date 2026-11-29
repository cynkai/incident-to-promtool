import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile


CLI = Path(__file__).resolve().parents[1] / "incident_to_promtool.py"
RULES = (b"# original\r\ngroups: []\r\n", b"# dependency\ngroups: []\n")


class CandidateExplainTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.archive = self.root / "candidate evidence.zip"
        self.destination = self.root / "chosen files"

    def write_archive(self, names, *, version=2, corrupt=None):
        members = {}
        candidates = []
        reports = {}
        for name in names:
            hashes = []
            for number, rule in enumerate(RULES, 1):
                digest = hashlib.sha256(rule).hexdigest()
                hashes.append(digest)
                members[f"rules/{digest}.yml"] = b"changed rule" if corrupt == f"rule-{number}" else rule
            row = {"name": name, "rules": hashes}
            if version == 2:
                markdown = f"## {name}\r\n\r\nEvidence from CI.  \r\n".encode()
                document = b'{ "candidate" : ' + json.dumps(name, ensure_ascii=False).encode() + b' }'
                reports[name] = {"markdown": markdown, "json": document}
                row["evidence"] = {}
                for fmt, suffix in (("markdown", "md"), ("json", "json")):
                    content = reports[name][fmt]
                    digest = hashlib.sha256(content).hexdigest()
                    row["evidence"][fmt] = digest
                    members[f"evidence/{digest}.{suffix}"] = b"changed report" if corrupt == fmt else content
            candidates.append(row)
        manifest = {"schema_version": version, "kind": "incident-to-promtool/passing-rules",
                    "gate": "regressions", "candidates": candidates}
        with ZipFile(self.archive, "w") as archive:
            archive.writestr("manifest.json", json.dumps(manifest))
            for path, data in members.items():
                archive.writestr(path, data)
        return reports

    def run_cli(self, *args, status=0):
        result = subprocess.run(
            [sys.executable, "-S", CLI, "export-candidate", self.archive, *args], cwd=self.root,
            env={**os.environ, "PATH": "", "PYTHONPATH": ""}, capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode, status, result.stderr.decode(errors="replace"))
        if status:
            self.assertEqual(result.stdout, b"")
        return result

    def test_explain_selects_exact_candidate_and_preserves_report_bytes(self):
        first, selected = "first", "--팀's 선택"
        reports = self.write_archive([first, selected])
        self.assertIn(b"--explain", self.run_cli("--list").stdout)
        self.assertIn(b"--candidate", self.run_cli("--explain", status=2).stderr)
        self.run_cli("--explain", "--candidate=", status=2)
        chosen = f"--candidate={selected}"
        self.assertEqual(self.run_cli("--explain", chosen).stdout, reports[selected]["markdown"])
        self.assertEqual(self.run_cli("--explain", "--format", "json", chosen).stdout, reports[selected]["json"])
        self.assertEqual(list(self.root.iterdir()), [self.archive])

    def test_optional_export_stages_original_rules_and_both_reports(self):
        reports = self.write_archive(["only"])["only"]
        self.assertEqual(self.run_cli("--explain", "--format", "markdown").stdout, reports["markdown"])
        rules = {f"rules-{n}.yml": rule for n, rule in enumerate(RULES, 1)}
        rules_only = self.root / "rules only"
        self.run_cli("--output-dir", rules_only)
        self.assertEqual({p.name: p.read_bytes() for p in rules_only.iterdir()}, rules)
        self.run_cli("--output-dir", self.destination, "--include-evidence")
        expected = {**rules, "review.md": reports["markdown"], "review.json": reports["json"]}
        self.assertEqual({p.name: p.read_bytes() for p in self.destination.iterdir()}, expected)

    def test_invalid_rule_or_report_publishes_no_evidence(self):
        for corrupt, fmt in (("rule-2", "markdown"), ("rule-2", "json"), ("markdown", "markdown"), ("json", "json")):
            with self.subTest(corrupt=corrupt, fmt=fmt):
                self.write_archive(["only"], corrupt=corrupt)
                self.run_cli("--explain", "--format", fmt, status=2)
                self.run_cli("--output-dir", self.destination, "--include-evidence", status=2)
                self.assertEqual(list(self.root.iterdir()), [self.archive])

    def test_legacy_archive_gives_a_recreation_command_only_for_evidence_requests(self):
        self.write_archive(["only"], version=1)
        self.assertNotIn(b"--explain", self.run_cli("--list").stdout)
        for options in (("--explain",), ("--output-dir", self.destination, "--include-evidence")):
            result = self.run_cli(*options, status=2)
            self.assertIn(b"--export-passing FILE --include-evidence", result.stderr)
        self.assertFalse(self.destination.exists())
        self.run_cli("--output-dir", self.destination)
        self.assertEqual((self.destination / "rules-1.yml").read_bytes(), RULES[0])

    def test_empty_archive_and_conflicting_modes(self):
        self.write_archive([])
        listing = self.run_cli("--list").stdout
        self.assertIn(b"No passing candidates", listing)
        self.assertIn(b"--explain", listing)
        self.assertIn(b"no passing candidates", self.run_cli("--explain", status=2).stderr)
        for options in (("--list", "--explain"), ("--explain", "--output-dir", self.destination),
                        ("--list", "--format", "markdown"), ("--output-dir", self.destination, "--format", "json"),
                        ("--list", "--include-evidence"), ("--explain", "--include-evidence")):
            with self.subTest(options=options):
                self.run_cli(*options, status=2)
        self.assertEqual(list(self.root.iterdir()), [self.archive])
