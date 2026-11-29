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


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "incident_to_promtool.py"
DEMO = ROOT / "demo"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))
GIT = shutil.which("git")
RULE_API = "monitoring.coreos.com/v1"
CONFIG_MAP = {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "unrelated"}}
KUBE = "--rule-format=kubernetes"


def cli(cwd, *args, status=0, no_site=False):
    interpreter = [sys.executable, "-S"] if no_site else [sys.executable]
    result = subprocess.run(
        [*interpreter, CLI, *args], cwd=cwd, env={**os.environ, "PATH": "", "PYTHONPATH": "", "PROMTOOL": ""},
        capture_output=True, timeout=30,
    )
    if result.returncode != status or (status == 2 and result.stdout):
        raise AssertionError(f"expected status {status}, got {result.returncode}\n{result.stderr!r}\n{result.stdout!r}")
    return result


def recording(expr="vector(1)"):
    return {
        "apiVersion": RULE_API, "kind": "PrometheusRule", "metadata": {"name": "signals", "namespace": "ops"},
        "spec": {"groups": [{"name": "signals", "rules": [{"record": "incident_probe", "expr": expr}]}]},
    }


def alert(hold):
    import yaml

    native = yaml.safe_load((DEMO / "after.rules.yml").read_bytes())
    native["groups"][0]["rules"][0]["for"] = hold
    return {"apiVersion": RULE_API, "kind": "PrometheusRule", "metadata": {"name": "payment"}, "spec": native}


def manifests(path, *documents):
    # JSON documents are YAML-compatible. Keep the leading comment to exercise rendered manifests.
    text = "\n---\n".join(json.dumps(doc, ensure_ascii=False) for doc in documents)
    path.write_text(f"# generated for {path.name}\n{text}\n", encoding="utf-8")
    return path.name


def mixed_list(resource):
    return {"apiVersion": "v1", "kind": "List", "items": [CONFIG_MAP, resource]}


@unittest.skipUnless(PROMTOOL and importlib.util.find_spec("yaml"), "needs real promtool and PyYAML")
class KubernetesCandidateInputsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        source = Path(temp.name)
        base = manifests(source / "before.yaml", CONFIG_MAP, mixed_list(recording()), alert("6m"))
        winner = manifests(source / "after.yaml", CONFIG_MAP, mixed_list(recording("vector(2)")), alert("2m"))
        cli(source, DEMO / "demo.json", "--matrix", DEMO / "incident.matrix.json", "--output", "payment.test.yml")
        cls.archive = source / "verified.zip"
        cli(source, "compare-candidates", "payment.test.yml", "--before", base, "--candidate", "before", base,
            "--candidate", "tuned", winner, KUBE, "--promtool", PROMTOOL, "--include-baseline", "--export-passing",
            cls.archive, "--json-report", "verified.json", status=1)
        rows = json.loads((source / "verified.json").read_bytes())["candidates"]
        if [(row["name"], row["passed"]) for row in rows] != [("before", False), ("tuned", True)]:
            raise AssertionError("expected only the tuned PrometheusRule to pass the incident")

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def exporter(self, mode, paths, *args, status=0, kube=True, no_site=False):
        against = [arg for path in paths for arg in ("--against", path)]
        return cli(self.root, "export-candidate", self.archive, mode, *against, *([KUBE] if kube else []), *args,
                   status=status, no_site=no_site)

    def current_pair(self, expression, hold):
        record = recording(expression)
        record["metadata"] = {"name": "redeployed", "namespace": "finance", "labels": {"revision": "new"}}
        first = manifests(self.root / "z-recording.yaml", CONFIG_MAP, mixed_list(record))
        # PrometheusRuleList items inherit the GVK and can omit metadata.
        typed = {"apiVersion": RULE_API, "kind": "PrometheusRuleList", "items": [{"spec": alert(hold)["spec"]}]}
        second = manifests(self.root / "a-alerts.yaml", typed)
        return [first, second]

    def check(self, paths, *args, status=0):
        return json.loads(self.exporter("--check-current", paths, "--format=json", *args, status=status).stdout)

    def test_metadata_and_comments_preserve_native_bytes_and_report_the_current_resource_locations(self):
        record = recording("vector(2)")
        record["metadata"] = {"name": "renamed", "namespace": "accounts", "annotations": {"chart": "v4"}}
        payment = alert("2m")
        payment["metadata"] = {"name": "renamed-payment"}
        path = manifests(self.root / "new rollout.yaml", CONFIG_MAP, mixed_list(record), payment)
        native_dir = self.root / "native"
        cli(self.root, "export-rules", path, "--output-dir", native_dir)
        report = self.check([path], "--expect=candidate")
        self.assertEqual((report["candidate"], report["status"], report["passed"], report["rule_format"]),
                         ("tuned", "candidate", True, "kubernetes"))
        resources = [{"document": 2, "item": 2, "name": "renamed", "namespace": "accounts"},
                     {"document": 3, "name": "renamed-payment"}]
        self.assertEqual([(r["path"], r["resource"]) for r in report["files"]], [(path, item) for item in resources])
        for index, row in enumerate(report["files"], 1):
            checksum = hashlib.sha256((native_dir / f"rules-{index}.yml").read_bytes()).hexdigest()
            self.assertEqual((row["current_sha256"], row["candidate_sha256"], row["match"]),
                             (checksum, checksum, "candidate"))
        self.assertEqual(self.exporter("--diff", [path]).stdout, b"")

    def test_order_partial_drift_and_missing_slots_in_a_multi_manifest_deployment(self):
        paths = self.current_pair("vector(2)", "6m")
        partial = self.check(paths, status=1)
        self.assertEqual(partial["status"], "partial")
        self.assertEqual([(r["path"], r["match"], r["resource"]) for r in partial["files"]], [
            (paths[0], "candidate", {"document": 2, "item": 2, "name": "redeployed", "namespace": "finance"}),
            (paths[1], "baseline", {"document": 1, "item": 1}),
        ])
        swapped = self.check(paths[::-1], status=1)
        self.assertEqual([r["path"] for r in swapped["files"]], paths[::-1])
        self.assertEqual([r["match"] for r in swapped["files"]], ["neither", "neither"])
        missing = self.check(paths[:1], status=1)["files"][1]
        self.assertIsNone(missing["path"])
        self.assertIsNone(missing["current_sha256"])
        self.assertNotIn("resource", missing)
        drifted = self.check(self.current_pair("vector(3)", "2m"), status=1)
        self.assertEqual((drifted["status"], [r["match"] for r in drifted["files"]]),
                         ("drifted", ["neither", "candidate"]))

    @unittest.skipUnless(GIT, "git apply is needed to verify the patch")
    def test_kubernetes_diff_applies_to_independently_converted_rules_and_matches_the_native_diff(self):
        paths = self.current_pair("vector(1)", "6m")
        self.assertEqual(self.check(paths, "--expect=baseline")["status"], "baseline")
        native = self.root / "native"
        cli(self.root, "export-rules", *paths, "--output-dir", native)
        native_files = [native / "rules-1.yml", native / "rules-2.yml"]
        patch = self.exporter("--diff", paths).stdout
        self.assertEqual(patch, self.exporter("--diff", native_files, kube=False, no_site=True).stdout)
        native_report = json.loads(self.exporter("--check-current", native_files, "--format=json",
                                                 kube=False, no_site=True).stdout)
        self.assertEqual(native_report["status"], "baseline")
        self.assertNotIn("rule_format", native_report)
        self.assertTrue(all("resource" not in row for row in native_report["files"]))
        applied = subprocess.run([GIT, "apply", "-p1", "-"], input=patch, cwd=native, capture_output=True, timeout=15)
        self.assertEqual(applied.returncode, 0, applied.stderr)
        winner = self.root / "winner"
        cli(self.root, "export-candidate", self.archive, "--output-dir", winner, no_site=True)
        self.assertEqual([p.read_bytes() for p in native_files],
                         [(winner / p.name).read_bytes() for p in native_files])

    def test_bad_later_manifest_or_missing_optional_dependency_emits_no_report_or_diff(self):
        current = self.current_pair("vector(1)", "6m")
        malformed = self.root / current[1]
        malformed.write_text("apiVersion: v1\nkind: List\nitems: [\n", encoding="utf-8")
        for mode in ("--check-current", "--diff"):
            with self.subTest(mode=mode):
                result = self.exporter(mode, current, status=2)
                self.assertIn(malformed.name.encode(), result.stderr)
                missing = self.exporter(mode, current[:1], no_site=True, status=2)
                self.assertIn(b"PyYAML", missing.stderr)
        for options in (["--list", KUBE], ["--explain", KUBE], ["--output-dir", "unused", KUBE],
                        ["--diff", KUBE], ["--diff", "--against", current[0], "--rule-format=helm"]):
            with self.subTest(options=options):
                cli(self.root, "export-candidate", self.archive, *options, status=2)
        self.assertFalse((self.root / "unused").exists())
