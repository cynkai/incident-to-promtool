"""Bundled payment incident for an offline first replay."""

from importlib.resources import files
from pathlib import Path


def sample_files():
    # Setuptools installs the checkout's demo files under this package.
    packaged = files(__name__).joinpath("samples")
    if packaged.is_dir():
        return packaged
    return Path(__file__).resolve().parents[1] / "demo"
