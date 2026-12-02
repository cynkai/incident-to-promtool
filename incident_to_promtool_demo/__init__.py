"""Bundled payment incidents for offline replay."""

from importlib.resources import files
import os
from pathlib import Path
import subprocess
import sys

import incident_to_promtool as cli


def sample_files():
    # Setuptools installs the checkout's demo files under this package.
    packaged = files(__name__).joinpath("samples")
    if packaged.is_dir():
        return packaged
    return Path(__file__).resolve().parents[1] / "demo"


def run_demo_cli(workspace, arguments, *, stdout, stderr=None, check=False):
    # The child and promtool run from a different directory than the caller.
    scratch = str(workspace.resolve())
    return subprocess.run(
        [sys.executable, str(Path(cli.__file__).resolve()), *arguments], cwd=workspace,
        env=dict(os.environ, TMPDIR=scratch, TMP=scratch, TEMP=scratch), stdout=stdout, stderr=stderr, check=check,
    )


def capture_demo_fixture(workspace, config, fixture, *, matrix="incident.matrix.json", summary="capture.json"):
    with (workspace / summary).open("wb") as output:
        run_demo_cli(workspace, [config, "--matrix", matrix, "--output", fixture,
                                 "--summary-format", "json"], stdout=output, check=True)
