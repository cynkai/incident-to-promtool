"""Create an applicable unified diff of the exact native rule-file bytes."""

import difflib
from io import BytesIO
from itertools import zip_longest
import os

from candidate_archive import open_candidate_archive, select_candidate
from fixture_inputs import open_regular_input


def current_snapshots(paths, read):
    """Read each physical file once and keep all supplied path labels in order."""
    by_path, by_file = {}, {}
    for path in paths:
        label = str(path)
        if label not in by_path:
            try:
                with open_regular_input(path) as source:
                    stat = os.fstat(source.fileno())
                    identity = (stat.st_dev, stat.st_ino) if stat.st_ino else label
                    if identity not in by_file:
                        try:
                            by_file[identity] = read(source)
                        except ValueError as exc:
                            raise ValueError(f"current rule file {label!r}: {exc}") from exc
                by_path[label] = by_file[identity]
            except OSError as exc:
                raise ValueError(f"could not read current rule file {label!r}: {exc}") from exc
        yield label, by_path[label]


def current_manifest_rules(paths):
    from kubernetes_rules import iter_manifest_rules

    return iter_manifest_rules(current_snapshots(paths, lambda source: source.read()), current_inventory=True)


def current_rules(paths):
    for path in paths:
        try:
            with open_regular_input(path) as source:
                contents = source.read()
        except OSError as exc:
            raise ValueError(f"could not read current rule file {str(path)!r}: {exc}") from exc
        yield contents


def append_slot_diff(patch, slot, before, after):
    if before == after:
        return
    filename = f"rules-{slot}.yml".encode("ascii")
    old_path, new_path = b"a/" + filename, b"b/" + filename
    patch.write(b"diff --git " + old_path + b" " + new_path + b"\n")
    if before is None:
        patch.write(b"new file mode 100644\n")
        old_path = b"/dev/null"
    if after is None:
        patch.write(b"deleted file mode 100644\n")
        new_path = b"/dev/null"
    if not before and not after:
        # Empty files have no hunk. The Git empty-blob ID distinguishes deletion from truncation.
        patch.write(b"index 0000000..e69de29\n" if before is None else b"index e69de29..0000000\n")
        patch.write(b"--- " + old_path + b"\n+++ " + new_path + b"\n")
        return

    # Patch tools split on LF alone. Preserve CR, arbitrary rule encodings, and missing final LFs.
    old_lines = BytesIO(before or b"").readlines()
    new_lines = BytesIO(after or b"").readlines()
    for line in difflib.diff_bytes(difflib.unified_diff, old_lines, new_lines, old_path, new_path):
        patch.write(line)
        if not line.endswith(b"\n"):
            patch.write(b"\n\\ No newline at end of file\n")


def candidate_rule_diff(archive_path, name, current_paths=None, rule_format="prometheus") -> bytes:
    """Compare ordered rule slots, verifying all inputs before returning any patch bytes."""
    if rule_format not in ("prometheus", "kubernetes"):
        raise ValueError("rule format must be prometheus or kubernetes")
    if rule_format == "kubernetes" and not current_paths:
        raise ValueError("Kubernetes rule format requires current manifests supplied with --against")
    patch = BytesIO()
    with open_candidate_archive(archive_path) as archive:
        candidate = select_candidate(archive.manifest["candidates"], name)
        if current_paths is None:
            before = archive.read_baseline_rules()
        elif rule_format == "kubernetes":
            before = (native for _, _, native in current_manifest_rules(current_paths))
        else:
            before = current_rules(current_paths)
        after = archive.read_rules(candidate)
        for slot, (old, new) in enumerate(zip_longest(before, after), 1):
            append_slot_diff(patch, slot, old, new)
    return patch.getvalue()
