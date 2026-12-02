import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "incident_to_promtool.py"
PROMTOOL = shutil.which(os.environ.get("PROMTOOL", "promtool"))


class GroupOrderDemoTests(unittest.TestCase):
    @unittest.skipUnless(PROMTOOL, "needs promtool")
    def test_group_order_changes_when_a_dependent_alert_first_fires(self):
        with TemporaryDirectory() as directory:
            workspace = Path(directory)
            env = dict(os.environ, PATH="", PROMTOOL=str(Path(PROMTOOL).resolve()))
            result = subprocess.run([sys.executable, "-E", "-S", CLI, "demo", "--group-order", "--output-dir", "replay"],
                                    cwd=workspace, env=env, capture_output=True, check=True, timeout=30)
            replay = workspace / "replay"
            self.assertEqual(result.stdout, (ROOT / "demo/group_order/review.md").read_bytes())
            self.assertEqual(result.stdout, (replay / "review.md").read_bytes())
            self.assertEqual({item.name for item in replay.iterdir()}, {
                "demo.json", "incident.matrix.json", "before.rules.yml", "after.rules.yml", "queue.test.yml",
                "capture.json", "review.md", "review.json", "review.xml",
            })
            report = json.loads((replay / "review.json").read_bytes())
            self.assertEqual(report["summary"]["before"], {"matched": 2, "total": 3})
            self.assertEqual(report["summary"]["after"], {"matched": 3, "total": 3})
            group, = report["timeline"]["groups"]
            self.assertEqual(group["before"]["first_firing_offset_ms"], 120000)
            self.assertEqual(group["after"]["first_firing_offset_ms"], 60000)
            xml = ElementTree.parse(replay / "review.xml").getroot()
            self.assertEqual((xml.get("tests"), xml.get("failures")), ("4", "0"))

            # Exercise the original rules again with both group orders on the same captured samples.
            config = json.loads((replay / "demo.json").read_bytes())
            config["rule_files"] = ["before.rules.yml"]
            for order, status in ((["paging", "recording"], 1), (["recording", "paging"], 0)):
                with self.subTest(order=order):
                    config["group_eval_order"] = order
                    (replay / "baseline.json").write_text(json.dumps(config), encoding="utf-8")
                    fixture = f"baseline-{order[0]}.yml"
                    subprocess.run([sys.executable, "-E", "-S", CLI, "baseline.json", "--matrix", "incident.matrix.json",
                                    "--output", fixture], cwd=replay, env=env, capture_output=True, check=True, timeout=30)
                    self.assertEqual(json.loads((replay / fixture).read_bytes())["group_eval_order"], order)
                    tested = subprocess.run([env["PROMTOOL"], "test", "rules", fixture], cwd=replay, env=env,
                                            capture_output=True, timeout=30)
                    self.assertEqual(tested.returncode, status, tested.stderr)

    def test_conflicting_demo_modes_leave_no_output(self):
        with TemporaryDirectory() as directory:
            for mode in ("--otel", "--routing"):
                with self.subTest(mode=mode):
                    result = subprocess.run([sys.executable, "-E", "-S", CLI, "demo", "--group-order", mode,
                                             "--output-dir", "replay"], cwd=directory, capture_output=True, timeout=10)
                    self.assertEqual(result.returncode, 2)
                    self.assertEqual(list(Path(directory).iterdir()), [])
