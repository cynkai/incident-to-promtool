"""Compare ordered local rule files with the recorded baseline and passing candidate."""

from itertools import chain, zip_longest
import os

from candidate_archive import open_candidate_archive, select_candidate
from fixture_inputs import open_regular_input
from incident_to_promtool import stream_sha256


def recorded_rules(archive_path, name):
    with open_candidate_archive(archive_path) as archive:
        if "baseline_rules" not in archive.manifest:
            raise ValueError("--check-current requires a recorded baseline. Create the passing-rules archive "
                             "with compare-candidates --export-passing FILE.zip --include-baseline.")
        candidate = select_candidate(archive.manifest["candidates"], name)
        # The readers verify the recorded SHA-256 against every rule member.
        for _ in chain(archive.read_baseline_rules(), archive.read_rules(candidate)):
            pass
        return candidate["name"], archive.manifest["baseline_rules"], candidate["rules"]


def current_digests(paths):
    by_path, by_file = {}, {}
    for path in paths:
        label = str(path)
        if label not in by_path:
            try:
                with open_regular_input(path) as source:
                    stat = os.fstat(source.fileno())
                    identity = (stat.st_dev, stat.st_ino) if stat.st_ino else label
                    if identity not in by_file:
                        by_file[identity] = stream_sha256(source)
                by_path[label] = by_file[identity]
            except OSError as exc:
                raise ValueError(f"could not read current rule file {label!r}: {exc}") from exc
        yield label, by_path[label]


def slot_match(baseline, current, candidate):
    if current == baseline:
        return "both" if current == candidate else "baseline"
    return "candidate" if current == candidate else "neither"


def check_current_rules(archive_path, name, current_paths, expectation="either") -> dict:
    if expectation not in ("either", "baseline", "candidate"):
        raise ValueError("expectation must be either, baseline or candidate")
    paths = list(current_paths or ())
    if not paths:
        raise ValueError("supply at least one current rule file with --against RULE")
    candidate_name, baseline, candidate = recorded_rules(archive_path, name)

    files = []
    for slot, (old, local, new) in enumerate(zip_longest(baseline, current_digests(paths), candidate), 1):
        # None means an absent slot. Even an empty file has a non-null digest.
        path, current = local if local is not None else (None, None)
        files.append({
            "slot": slot, "path": path, "baseline_sha256": old, "current_sha256": current,
            "candidate_sha256": new, "match": slot_match(old, current, new),
        })

    matches = {row["match"] for row in files}
    if matches == {"both"}:
        status = "unchanged"
    elif matches <= {"both", "baseline"}:
        status = "baseline"
    elif matches <= {"both", "candidate"}:
        status = "candidate"
    elif "neither" in matches:
        status = "drifted"
    else:
        status = "partial"
    passed = status == "unchanged" or (status in ("baseline", "candidate") and expectation in ("either", status))
    return {
        "schema_version": 1, "candidate": candidate_name, "status": status,
        "expectation": expectation, "passed": passed, "files": files,
    }
