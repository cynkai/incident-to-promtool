"""Pack verified working inputs and read them by their recorded CLI slots."""

from contextlib import contextmanager, ExitStack
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import struct
from typing import BinaryIO
from zipfile import BadZipFile, ZIP_STORED, ZipFile, ZipInfo

from fixture_inputs import InputInventory, open_regular_input, read_input_manifest


MANIFEST = "manifest.json"
MAX_MANIFEST_BYTES = 16 * 1024 * 1024
COPY_CHUNK = 1024 * 1024


def member_name(ordinal):
    return f"{ordinal:06d}"


def stored_file(name):
    entry = ZipInfo(name)  # Fixed timestamp and permissions for reproducible archives.
    entry.create_system = 3
    entry.external_attr = (stat.S_IFREG | 0o600) << 16
    return entry


def write_input_archive(inventory: InputInventory, output_stream: BinaryIO, base_dir: Path):
    """Write a verified inventory and its input bytes to the caller's staged stream."""
    manifest = {"fixture_inputs": inventory.files, "fixture_inputs_sha256": inventory.sha256()}
    document = json.dumps(manifest, separators=(",", ":")).encode("ascii") + b"\n"
    if len(document) > MAX_MANIFEST_BYTES:
        raise ValueError("fixture input archive manifest exceeds 16 MiB")
    with ZipFile(output_stream, "w") as archive:
        for ordinal, row in enumerate(inventory.files, 1):
            path = base_dir / row["path"]
            digest = hashlib.sha256()
            try:
                with open_regular_input(path) as source, archive.open(
                    stored_file(member_name(ordinal)), "w", force_zip64=True,
                ) as destination:
                    while chunk := source.read(COPY_CHUNK):
                        destination.write(chunk)
                        digest.update(chunk)
            except OSError as exc:
                raise OSError(f"could not pack {row['role']} {row['path']!r}: {exc}") from exc
            actual = digest.hexdigest()
            if actual != row["sha256"]:
                raise ValueError(f"{row['role']} {row['path']!r}: SHA-256 mismatch: "
                                 f"expected {row['sha256']}, actual {actual}")
        archive.writestr(stored_file(MANIFEST), document)


@contextmanager
def zip_errors(description):
    try:
        yield
    except (BadZipFile, EOFError, RuntimeError, UnicodeError, struct.error, OverflowError) as exc:
        raise ValueError(f"could not read {description}: {exc}") from exc


def read_member(archive, name, description="fixture input archive"):
    data = archive.read(name)
    if len(data) != archive.getinfo(name).file_size:
        raise ValueError(f"{description} member {name!r} has the wrong size")
    return data


def stored_archive_members(archive, archive_size, description):
    names = set()
    for entry in archive.infolist():
        name = entry.filename
        if name in names:
            raise ValueError(f"duplicate {description} member {name!r}")
        names.add(name)
        kind = stat.S_IFMT(entry.external_attr >> 16) if entry.create_system == 3 else 0
        if (entry.orig_filename != name or entry.is_dir() or entry.external_attr & 0x10
                or kind not in (0, stat.S_IFREG)):
            raise ValueError(f"{description} member {name!r} must be a regular file")
        if entry.flag_bits & (0x01 | 0x40):
            raise ValueError(f"encrypted {description} member {name!r}")
        if entry.compress_type != ZIP_STORED or entry.compress_size != entry.file_size or entry.file_size > archive_size:
            raise ValueError(f"{description} member {name!r} must use ZIP_STORED with a valid size")
    if MANIFEST not in names:
        raise ValueError(f"{description} is missing {MANIFEST}")
    if archive.getinfo(MANIFEST).file_size > MAX_MANIFEST_BYTES:
        raise ValueError(f"{description} manifest exceeds 16 MiB")
    return names


def read_archive_inventory(archive, archive_size):
    names = stored_archive_members(archive, archive_size, "fixture input archive")
    inventory = read_input_manifest(io.BytesIO(read_member(archive, MANIFEST)))
    for ordinal in range(1, len(inventory.files) + 1):
        name = member_name(ordinal)
        if name not in names:
            raise ValueError(f"fixture input archive is missing member {name!r}")
        names.remove(name)
    names.remove(MANIFEST)
    if names:
        raise ValueError(f"unexpected fixture input archive member {min(names)!r}")
    return inventory


@contextmanager
def open_input_archive(path, layout):
    """Yield a sequential reader. Paths are compared as labels and never opened."""
    description = f"fixture input archive {str(path)!r}"
    with open_regular_input(path) as source, ExitStack() as stack:
        with zip_errors(description):
            archive = stack.enter_context(ZipFile(source))
            inventory = read_archive_inventory(archive, os.fstat(source.fileno()).st_size)
        slots = [(role, str(label)) for role, label in layout]
        if len(slots) != len(inventory.files):
            raise ValueError(f"fixture input archive layout contains {len(inventory.files)} files, "
                             f"the command specifies {len(slots)}")
        for ordinal, (slot, row) in enumerate(zip(slots, inventory.files), 1):
            if slot != (row["role"], row["path"]):
                raise ValueError(f"fixture input archive layout mismatch at slot {ordinal}: "
                                 f"archive {row['role']} {row['path']!r}, command {slot[0]} {slot[1]!r}")
        position = 0

        def read(role, path):
            nonlocal position
            if position >= len(slots) or slots[position] != (role, str(path)):
                raise ValueError(f"unexpected fixture input archive read at slot {position + 1}: {role} {str(path)!r}")
            row = inventory.files[position]
            position += 1
            name = member_name(position)
            with zip_errors(f"{description}, {role} {str(path)!r}"):
                data = read_member(archive, name)
            actual = hashlib.sha256(data).hexdigest()
            if actual != row["sha256"]:
                raise ValueError(f"fixture input archive {role} {str(path)!r}: SHA-256 mismatch: "
                                 f"expected {row['sha256']}, actual {actual}")
            return data

        yield read
