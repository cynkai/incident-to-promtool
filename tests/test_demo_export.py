from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from incident_to_promtool_demo.export_example import export_example


class DemoExportTests(unittest.TestCase):
    def test_only_one_exporter_can_publish_to_a_new_directory(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            destination = root / "saved"
            examples = [root / str(number) for number in range(4)]
            names = ["input.json", "review.md"]
            for example in examples:
                example.mkdir()
                for name in names:
                    (example / name).write_text(example.name)

            def publish(example):
                try:
                    export_example(example, destination, names)
                except FileExistsError:
                    return None
                return example.name

            with ThreadPoolExecutor(max_workers=len(examples)) as pool:
                winner, = [name for name in pool.map(publish, examples) if name is not None]
            self.assertEqual({path.name: path.read_text() for path in destination.iterdir()},
                             {name: winner for name in names})
            self.assertEqual(set(root.iterdir()), {*examples, destination})

    def test_failed_export_removes_only_its_own_files(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            destination = root / "saved"
            names = ["replaced.txt", "remove.txt", "conflict.txt"]
            for name in names:
                (root / name).write_text("source")
            original_copy = shutil.copyfileobj

            def competing_writer(source, output):
                original_copy(source, output)
                if Path(output.name).name == "remove.txt":
                    replacement = root / "foreign.tmp"
                    replacement.write_text("replacement")
                    replacement.replace(destination / "replaced.txt")
                    (destination / "conflict.txt").write_text("conflict")

            with patch("incident_to_promtool_demo.export_example.shutil.copyfileobj", side_effect=competing_writer):
                with self.assertRaises(FileExistsError):
                    export_example(root, destination, names)
            self.assertEqual({path.name: path.read_text() for path in destination.iterdir()},
                             {"replaced.txt": "replacement", "conflict.txt": "conflict"})
            self.assertEqual(set(root.iterdir()), {destination, *(root / name for name in names)})

    def test_missing_source_rolls_back_the_directory(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "present").write_text("source")
            with self.assertRaises(FileNotFoundError):
                export_example(root, root / "saved", ["present", "missing"])
            self.assertEqual(list(root.iterdir()), [root / "present"])
