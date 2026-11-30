"""Select an isolated Python environment for GitHub Action commands."""

from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


@contextmanager
def check_python(yaml_required_by):
    if not yaml_required_by:
        yield [sys.executable, "-E", "-S"]
        return

    # An active venv or system installation can supply PyYAML without network access.
    probe = "import sys, yaml; sys.exit(yaml.__version__.split('.')[0] != '6')"
    if subprocess.run([sys.executable, "-I", "-c", probe], stderr=subprocess.DEVNULL).returncode == 0:
        yield [sys.executable, "-E", "-s"]
        return

    with TemporaryDirectory(dir=os.environ["RUNNER_TEMP"], prefix="incident-check-venv-") as directory:
        python = Path(directory) / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        try:
            subprocess.run([sys.executable, "-I", "-m", "venv", directory], check=True)
            subprocess.run([python, "-I", "-m", "pip", "install", "--disable-pip-version-check", "--no-deps",
                            "PyYAML==6.0.3"], check=True)
        except (OSError, subprocess.CalledProcessError) as error:
            raise ValueError(f"{yaml_required_by} require PyYAML 6. Could not install PyYAML==6.0.3 in a temporary "
                             "environment. For offline runs, install it in the action's python3 environment.") from error
        yield [str(python), "-E", "-s"]
