"""Compare ordered local rule files with the recorded baseline and passing candidate."""

import hashlib
from itertools import zip_longest

from candidate_archive import open_candidate_archive, select_candidate
from candidate_diff import current_manifest_rules, current_snapshots
from incident_to_promtool import stream_sha256
from rule_inventory import RuleInventory, field_report, name_report


def recorded_rules(archive_path, name, compare_rule_names, compare_rule_fields):
    with open_candidate_archive(archive_path) as archive:
        if "baseline_rules" not in archive.manifest:
            raise ValueError("--check-current requires a recorded baseline. Create the passing-rules archive "
                             "with compare-candidates --export-passing FILE.zip --include-baseline.")
        candidate = select_candidate(archive.manifest["candidates"], name)
        # The readers verify the recorded SHA-256 against every rule member.
        reference = RuleInventory()
        for side, documents in (("baseline", archive.read_baseline_rules()), ("candidate", archive.read_rules(candidate))):
            names = side == compare_rule_names
            fields = side == compare_rule_fields
            for slot, native in enumerate(documents, 1):
                if names or fields:
                    reference.collect(f"{archive_path}, {side} rule file {slot}", native, names=names, fields=fields)
        return candidate["name"], archive.manifest["baseline_rules"], candidate["rules"], reference


def current_digests(paths, rule_format, current, *, names, fields):
    if rule_format == "kubernetes":
        for path, resource, native in current_manifest_rules(paths):
            if names or fields:
                location = f"{path}, document {resource['document']}"
                if "item" in resource:
                    location += f", item {resource['item']}"
                current.collect(location, native, names=names, fields=fields)
            yield path, resource, hashlib.sha256(native).hexdigest()
    elif names or fields:
        def digest_and_inventory(source):
            document = source.read()
            snapshot = RuleInventory()
            snapshot.collect("native rules", document, names=names, fields=fields)
            return hashlib.sha256(document).hexdigest(), snapshot

        for path, (digest, snapshot) in current_snapshots(paths, digest_and_inventory):
            current.add_file_slot(snapshot)
            yield path, None, digest
    else:
        for path, digest in current_snapshots(paths, stream_sha256):
            yield path, None, digest


def slot_match(baseline, current, candidate):
    if current == baseline:
        return "both" if current == candidate else "baseline"
    return "candidate" if current == candidate else "neither"


def check_current_rules(archive_path, name, current_paths, expectation="either", rule_format="prometheus",
                        compare_rule_names=None, compare_rule_fields=None) -> dict:
    if expectation not in ("either", "baseline", "candidate"):
        raise ValueError("expectation must be either, baseline or candidate")
    if rule_format not in ("prometheus", "kubernetes"):
        raise ValueError("rule format must be prometheus or kubernetes")
    if compare_rule_names not in (None, "baseline", "candidate"):
        raise ValueError("compare_rule_names must be baseline or candidate")
    if compare_rule_fields not in (None, "baseline", "candidate"):
        raise ValueError("compare_rule_fields must be baseline or candidate")
    paths = list(current_paths or ())
    if not paths:
        raise ValueError("supply at least one current rule file with --against RULE")
    candidate_name, baseline, candidate, reference = recorded_rules(
        archive_path, name, compare_rule_names, compare_rule_fields,
    )
    current_inventory = RuleInventory()

    files = []
    local_digests = current_digests(paths, rule_format, current_inventory,
                                    names=compare_rule_names is not None, fields=compare_rule_fields is not None)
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
    if compare_rule_names is not None:
        report["rule_names"] = name_report(reference, current_inventory, compare_rule_names)
    if compare_rule_fields is not None:
        report["rule_fields"] = field_report(reference, current_inventory, compare_rule_fields)
    return report
