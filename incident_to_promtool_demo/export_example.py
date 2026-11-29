"""Publish a demo's generated inputs and reports in a new directory."""

from contextlib import ExitStack
import errno
import os
from pathlib import Path
import shutil


def remove_created(path, identity, *, directory=False):
    try:
        current = path.lstat()
        if not os.path.samestat(current, identity):
            return
        if directory:
            path.rmdir()
        elif current.st_size == identity.st_size and current.st_mtime_ns == identity.st_mtime_ns:
            path.unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        if not directory or exc.errno not in (errno.ENOTEMPTY, errno.EEXIST):
            raise


def export_example(example, destination, names):
    """Copy named files without replacing any existing destination or file."""
    with ExitStack() as rollback:
        destination.mkdir()
        rollback.callback(remove_created, destination, destination.lstat(), directory=True)
        for name in names:
            filename = Path(name)
            if filename.name in ("", "..") or filename != Path(filename.name):
                raise ValueError(f"expected an example filename, got {str(name)!r}")
            target = destination / filename
            with (example / filename).open("rb") as source, target.open("xb") as output:
                try:
                    shutil.copyfileobj(source, output)
                finally:
                    try:
                        output.flush()
                    finally:
                        rollback.callback(remove_created, target, os.fstat(output.fileno()))
        rollback.pop_all()
