"""Compare ordered local rule files with the recorded baseline and passing candidate."""

from collections import Counter
import hashlib
from itertools import zip_longest

from candidate_archive import open_candidate_archive, select_candidate
from candidate_diff import current_manifest_rules, current_snapshots
from incident_to_promtool import stream_sha256


def rule_name_counts(source, document):
    from prometheus_rules import iter_native_rules

    hint = ("Rule name comparison requires PyYAML 6. Install it with "
            "python3 -m pip install 'incident-to-promtool[review]' or 'PyYAML>=6,<7'.")
    entries = iter_native_rules([(source, document)], dependency_error=hint, review=True)
    return Counter((kind, name) for kind, name, _, _ in entries)


def recorded_rules(archive_path, name, compare_rule_names):
    with open_candidate_archive(archive_path) as archive:
        if "baseline_rules" not in archive.manifest:
            raise ValueError("--check-current requires a recorded baseline. Create the passing-rules archive "
                             "with compare-candidates --export-passing FILE.zip --include-baseline.")
        candidate = select_candidate(archive.manifest["candidates"], name)
        # The readers verify the recorded SHA-256 against every rule member.
        counts = Counter()
        for side, documents in (("baseline", archive.read_baseline_rules()), ("candidate", archive.read_rules(candidate))):
            for slot, native in enumerate(documents, 1):
                if side == compare_rule_names:
                    counts.update(rule_name_counts(f"{archive_path}, {side} rule file {slot}", native))
        return candidate["name"], archive.manifest["baseline_rules"], candidate["rules"], counts


def digest_and_names(source):
    document = source.read()
    return hashlib.sha256(document).hexdigest(), rule_name_counts("native rules", document)


def current_digests(paths, rule_format, counts):
    if rule_format == "kubernetes":
        for path, resource, native in current_manifest_rules(paths):
            if counts is not None:
                location = f"{path}, document {resource['document']}"
                if "item" in resource:
                    location += f", item {resource['item']}"
                counts.update(rule_name_counts(location, native))
            yield path, resource, hashlib.sha256(native).hexdigest()
    elif counts is not None:
        for path, (digest, names) in current_snapshots(paths, digest_and_names):
            counts.update(names)
            yield path, None, digest
    else:
        for path, digest in current_snapshots(paths, stream_sha256):
            yield path, None, digest


def slot_match(baseline, current, candidate):
    if current == baseline:
        return "both" if current == candidate else "baseline"
    return "candidate" if current == candidate else "neither"


def check_current_rules(archive_path, name, current_paths, expectation="either", rule_format="prometheus",
                        compare_rule_names=None) -> dict:
    if expectation not in ("either", "baseline", "candidate"):
        raise ValueError("expectation must be either, baseline or candidate")
    if rule_format not in ("prometheus", "kubernetes"):
        raise ValueError("rule format must be prometheus or kubernetes")
    if compare_rule_names not in (None, "baseline", "candidate"):
        raise ValueError("compare_rule_names must be baseline or candidate")
    paths = list(current_paths or ())
    if not paths:
        raise ValueError("supply at least one current rule file with --against RULE")
    candidate_name, baseline, candidate, reference_names = recorded_rules(archive_path, name, compare_rule_names)
    current_names = Counter() if compare_rule_names is not None else None

    files = []
    local_digests = current_digests(paths, rule_format, current_names)
    for slot, (old, local, new) in enumerate(zip_longest(baseline, local_digests, candidate), 1):
        # None means an absent slot. Even an empty file has a non-null digest.
        path, resource, current = local if local is not None else (None, None, None)
        row = {
            "slot": slot, "path": path, "baseline_sha256": old, "current_sha256": current,
            "candidate_sha256": new, "match": slot_match(old, current, new),
        }
        if resource is not None:
            row["resource"] = resource
        files.append(row)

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
    report = {
        "schema_version": 1, "candidate": candidate_name, "status": status,
        "expectation": expectation, "passed": passed, "files": files,
    }
    if rule_format == "kubernetes":
        report["rule_format"] = rule_format
        populated = {row["path"] for row in files if row["path"] is not None}
        without_rules = [path for path in dict.fromkeys(map(str, paths)) if path not in populated]
        if without_rules:
            report["manifests_without_rules"] = without_rules
    if current_names is not None:
        changes = [
            {"kind": kind, "name": name, "reference_count": reference_names[kind, name],
             "current_count": current_names[kind, name]}
            for kind, name in sorted(reference_names.keys() | current_names.keys())
            if reference_names[kind, name] != current_names[kind, name]
        ]
        report["rule_names"] = {"reference": compare_rule_names, "changes": changes}
    return report
