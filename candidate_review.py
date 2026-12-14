"""Combine a candidate's recorded comparisons after verifying its native rules and evidence."""

from collections import Counter
import json
import math

from candidate_archive import open_candidate_archive, select_candidate
from candidate_reports import TIMING_REQUIREMENTS
from fixture_inputs import checked_sha256, inventory_from_report, reject_constant, unique_object
from incident_to_promtool import ALERT_COVERAGE_MODES, validate_match_labels
from prometheus_rules import valid_prometheus_name


HISTORY_GATES = ("quiet_gate", "instance_gate", "distinct_instance_gate")


def finite_float(value):
    number = float(value)
    if not math.isfinite(number):
        reject_constant(value)
    return number


def number(value, label, minimum=0):
    if type(value) is not int or value < minimum:
        raise ValueError(f"{label} must be an integer at least {minimum}")
    return value


def text_label(value, label):
    if not isinstance(value, str) or not value or "\0" in value:
        raise ValueError(f"{label} must be a nonempty string without NUL")
    return value


def rows(value, label):
    if not isinstance(value, list) or not value or not all(isinstance(row, dict) for row in value):
        raise ValueError(f"{label} must be a nonempty array of objects")
    return value


def passed(gate, label):
    if not isinstance(gate, dict) or gate.get("passed") is not True:
        raise ValueError(f"{label} must record a passing result")


def checkpoint_counts(record, side):
    matched = number(record[side]["matched"], f"{side}.matched")
    total = number(record[side]["total"], f"{side}.total")
    if matched > total:
        raise ValueError(f"{side}.matched exceeds {side}.total")
    return matched, total


def validate_checkpoints(report, gate, fixtures):
    passed(report["gate"], "checkpoint gate")
    if report["gate"].get("mode") != gate:
        raise ValueError("checkpoint gate does not match the archive manifest")
    summary = report["summary"]
    all_changes = Counter()
    after_matched = before_matched = total = 0
    categories = ("fixed", "newly_failed", "still_failing")
    for fixture in fixtures:
        before, count = checkpoint_counts(fixture, "before")
        after, after_total = checkpoint_counts(fixture, "after")
        if not isinstance(fixture["changes"], list):
            raise ValueError("fixture changes must be an array")
        changes = Counter(row["change"] for row in fixture["changes"])
        if (changes.keys() - set(categories) or count != after_total
                or count - before != changes["fixed"] + changes["still_failing"]
                or count - after != changes["newly_failed"] + changes["still_failing"]):
            raise ValueError("fixture checkpoint changes disagree with its counts")
        all_changes.update(changes)
        before_matched += before
        after_matched += after
        total += count
    if (checkpoint_counts(summary, "after") != (after_matched, total)
            or checkpoint_counts(summary, "before") != (before_matched, total)
            or any(number(summary[k], k) != all_changes[k] for k in categories)):
        raise ValueError("fixture checkpoint counts do not match the comparison summary")
    if all_changes["newly_failed"] or (gate == "strict" and after_matched != total):
        raise ValueError(f"checkpoint counts are inconsistent with a passing {gate} gate")


def validate_alert_coverage(coverage, fixtures):
    passed(coverage, "alert coverage")
    mode = coverage["mode"]
    if mode not in ALERT_COVERAGE_MODES:
        raise ValueError("unknown alert coverage mode")
    # Only the recorded comparison is available offline. Reconcile the alert
    # totals and fixture references with its checkpoint counts and changes.
    totals = {fixture["path"]: fixture["after"]["total"] for fixture in fixtures}
    if len(totals) != len(fixtures):
        raise ValueError("duplicate fixture in alert coverage comparison")
    names = {path: set() for path in totals}
    seen = set()
    total = 0
    for check in rows(coverage["checks"], "alert coverage checks"):
        name = text_label(check["alertname"], "alert coverage name")
        if name in seen or check["status"] != "covered":
            raise ValueError("duplicate or uncovered alert in passing alert coverage")
        seen.add(name)
        number(check["rule_count"], "alert rule count", 1)
        count = number(check["checkpoints"], "alert checkpoints", 1)
        positive = number(check["positive_checkpoints"], "positive checkpoints", 1 if mode == "positive" else 0)
        paths = check["fixtures"]
        if (not isinstance(paths, list) or not paths or any(not isinstance(p, str) or p not in totals for p in paths)
                or len(set(paths)) != len(paths)):
            raise ValueError("invalid fixture references in alert coverage")
        if positive > count or not len(paths) <= count <= sum(totals[path] for path in paths):
            raise ValueError("inconsistent checkpoint counts in alert coverage")
        for path in paths:
            names[path].add(name)
        total += count
    if total != sum(totals.values()):
        raise ValueError("alert coverage checkpoint counts disagree with the comparison")
    for fixture in fixtures:
        path = fixture["path"]
        if not 1 <= len(names[path]) <= totals[path] or any(
            row["alertname"] not in names[path] for row in fixture["changes"]
        ):
            raise ValueError("alert coverage disagrees with fixture checkpoints")


def fixture_digests(report, fixtures):
    for fixture in fixtures:
        text_label(fixture["path"], "fixture path")
    digests = [checked_sha256(f["sha256"], "fixture sha256") if "sha256" in f else None for f in fixtures]
    if "fixture_inputs" in report:
        # A working-tree capture can record digests only in its per-file inventory.
        inventory = inventory_from_report(report)
        records = [row for row in inventory.files if row["role"] == "fixture"]
        if [row["path"] for row in records] != [f["path"] for f in fixtures]:
            raise ValueError("fixture_inputs paths or order do not match the comparison fixtures")
        for index, record in enumerate(records):
            if digests[index] not in (None, record["sha256"]):
                raise ValueError(f"fixture_inputs SHA-256 disagrees with fixture {record['path']!r}")
            digests[index] = record["sha256"]
    return digests


def validate_firing_history(check, group):
    # Comparisons record the full timeline from zero. Validate it without
    # expanding potentially large archived intervals into individual ticks.
    step = number(check["evaluation_interval_ms"], "evaluation interval", 1)
    end = check["end_offset_ms"]
    if check["start_offset_ms"] != 0 or end % step:
        raise ValueError("recorded timeline must span complete evaluation steps from zero")
    for side in ("before", "after"):
        observation = group[side]
        intervals = observation["firing_intervals"]
        if not isinstance(intervals, list):
            raise ValueError("firing intervals must be an array")
        earliest_start = 0
        total = 0
        for interval in intervals:
            begin = number(interval["start_offset_ms"], "interval start", earliest_start)
            finish = number(interval["end_offset_ms"], "interval end", begin)
            if finish > end or begin % step or finish % step:
                raise ValueError("invalid firing interval in recorded timeline")
            # Two intervals require a non-firing tick between them.
            earliest_start = finish + 2 * step
            total += (finish - begin) // step + 1
        first = intervals[0]["start_offset_ms"] if intervals else None
        observed = observation["first_firing_offset_ms"]
        if observed is not None:
            number(observed, "first firing")
        if number(observation["firing_ticks"], "firing ticks") != total or observed != first:
            raise ValueError("observations disagree with the recorded firing intervals")


def validate_quiet_group(check, group, row, limit):
    if limit > check["end_offset_ms"]:
        raise ValueError("quiet window is outside the recorded timeline")
    step = check["evaluation_interval_ms"]
    for side in ("before", "after"):
        ticks = sum(
            (min(interval["end_offset_ms"], limit) - interval["start_offset_ms"]) // step + 1
            for interval in group[side]["firing_intervals"] if interval["start_offset_ms"] <= limit
        )
        first = group[side]["first_firing_offset_ms"]
        recorded = row[f"{side}_first_firing_offset_ms"]
        if recorded is not None:
            number(recorded, "quiet window first firing")
        if (number(row[f"{side}_firing_ticks"], "quiet window firing ticks") != ticks
                or recorded != (first if ticks else None)):
            raise ValueError("quiet check disagrees with the recorded firing intervals")
        if side == "after" and ticks:
            raise ValueError("candidate fired during the recorded quiet window")


def validate_instance_group(check, group, row, limit):
    if (number(row["excess_ticks"], "excess ticks") or row["first_excess_offset_ms"] is not None
            or row["first_excess_count"] is not None):
        raise ValueError("passing instance check records an excess")
    for side in ("before", "after"):
        peak = number(row[f"{side}_peak"], "peak firing instances")
        offset = row[f"{side}_peak_offset_ms"]
        intervals = group[side]["firing_intervals"]
        if side == "after" and peak > limit:
            raise ValueError("candidate peak exceeds its recorded instance limit")
        if not intervals:
            if peak or offset is not None:
                raise ValueError("instance peak recorded for a quiet group")
            continue
        # A peak of one must begin at the first firing. Higher peaks can
        # first occur at any firing tick, including in a later episode.
        if (not peak or number(offset, "peak offset") % check["evaluation_interval_ms"]
                or not any(i["start_offset_ms"] <= offset <= i["end_offset_ms"] for i in intervals)
                or (peak == 1 and offset != group[side]["first_firing_offset_ms"])):
            raise ValueError("instance peak disagrees with the recorded firing intervals")


def validate_distinct_instance_group(group, row, limit, labels):
    if row["first_excess_offset_ms"] is not None or row["first_excess_count"] is not None:
        raise ValueError("passing distinct instance check records an excess")
    for side in ("before", "after"):
        count = number(row[f"{side}_distinct"], "distinct firing instances")
        varying = row[f"{side}_varying_labels"]
        if (not isinstance(varying, list)
                or any(not valid_prometheus_name(key) or key == "alertname" or key in labels for key in varying)
                or varying != sorted(set(varying))):
            raise ValueError("invalid varying label names in distinct instance check")
        if bool(count) != bool(group[side]["firing_ticks"]) or bool(varying) != (count > 1):
            raise ValueError("distinct instance count disagrees with firing ticks or varying labels")
        if side == "after" and count > limit:
            raise ValueError("candidate exceeds its recorded distinct instance limit")


def validate_timeline(check, paths, *, policy=False):
    fixture = text_label(check["fixture_path"], "timeline fixture path")
    if fixture not in paths:
        raise ValueError("timeline fixture path is missing from the comparison")
    alertname = text_label(check["alertname"], "timeline alertname")
    labels = validate_match_labels(check["match_labels"]) if "match_labels" in check else {}
    start = number(check["start_offset_ms"], "timeline start")
    end = number(check["end_offset_ms"], "timeline end", start)
    verify_history = any(key in check for key in HISTORY_GATES)
    groups = {}
    for group in rows(check["groups"], "timeline groups"):
        group_id = number(group["group"], "timeline group", 1)
        if group_id in groups:
            raise ValueError("duplicate timeline group")
        groups[group_id] = group
        if verify_history:
            validate_firing_history(check, group)
        first = group["after"]["first_firing_offset_ms"]
        if first is not None and number(first, "candidate first firing", start) > end:
            raise ValueError("candidate first firing is outside the observed window")
    if "passed" in check:
        passed(check, "timeline")
    if policy and not any(key in check for key in TIMING_REQUIREMENTS):
        raise ValueError("a timeline policy check must record a timing gate")
    for key, (label, limit_key) in TIMING_REQUIREMENTS.items():
        if key not in check:
            continue
        gate = check[key]
        passed(gate, label)
        if gate["mode"] != limit_key.removesuffix("_ms").replace("_", "-"):
            raise ValueError(f"{label} has an inconsistent timing gate mode")
        limit = number(gate[limit_key], limit_key)
        checked_groups = set()
        seen = set()
        for row in rows(gate["groups"], f"{label} groups"):
            group_id = number(row["group"], f"{label} group", 1)
            if group_id not in groups or group_id in seen:
                raise ValueError(f"{label} refers to a duplicate or unknown timeline group")
            seen.add(group_id)
            if key == "gate" and row["status"] == "no_baseline":
                if verify_history and groups[group_id]["before"]["first_firing_offset_ms"] is not None:
                    raise ValueError("delay check omits a recorded baseline firing")
                continue
            if row["status"] != "passed":
                raise ValueError(f"{label} group {group_id} did not pass")
            checked_groups.add(group_id)
            if key == "quiet_gate":
                validate_quiet_group(check, groups[group_id], row, limit)
                continue
            if key == "instance_gate":
                validate_instance_group(check, groups[group_id], row, limit)
                continue
            if key == "distinct_instance_gate":
                validate_distinct_instance_group(groups[group_id], row, limit, labels)
                continue
            if key == "gate":
                observed = row["first_firing_delta_ms"]
                if type(observed) is not int:
                    raise ValueError("firing shift must be an integer")
                if verify_history:
                    before, after = (groups[group_id][side]["first_firing_offset_ms"] for side in ("before", "after"))
                    if before is None or after is None or observed != after - before:
                        raise ValueError("firing shift disagrees with the recorded firing intervals")
            else:
                field = {"deadline_gate": "after_first_firing_offset_ms", "resolution_gate": "after_resolved_offset_ms",
                         "refire_gate": "after_refires"}[key]
                observed = number(row[field], field)
                if verify_history:
                    intervals = groups[group_id]["after"]["firing_intervals"]
                    if not intervals:
                        raise ValueError(f"{label} requires a recorded firing")
                    if key == "deadline_gate":
                        expected = intervals[0]["start_offset_ms"]
                    elif key == "resolution_gate":
                        expected = intervals[-1]["end_offset_ms"] + check["evaluation_interval_ms"]
                    else:
                        expected = len(intervals) - 1
                    if observed != expected or (key == "resolution_gate" and observed > end):
                        raise ValueError(f"{label} disagrees with the recorded firing intervals")
            if observed > limit:
                raise ValueError(f"{label} group {group_id} exceeds its recorded limit")
        if key in HISTORY_GATES and checked_groups != groups.keys():
            raise ValueError(f"{label} must cover every selected timeline group")
        if number(gate["checked_groups"], "checked_groups", 1) != len(checked_groups):
            raise ValueError(f"{label} checked_groups is inconsistent with its recorded groups")
    if "instance_gate" in check and "distinct_instance_gate" in check:
        # Gate rows can arrive in a different order. Both cover every group.
        peaks = {row["group"]: row for row in check["instance_gate"]["groups"]}
        for row in check["distinct_instance_gate"]["groups"]:
            group_id = row["group"]
            for side in ("before", "after"):
                peak = peaks[group_id][f"{side}_peak"]
                ticks = groups[group_id][side]["firing_ticks"]
                if not peak <= row[f"{side}_distinct"] <= peak * ticks:
                    raise ValueError("distinct instance count disagrees with peak and firing ticks")
    return fixture, alertname, tuple(labels.items())


def checked_comparison(document, gate):
    report = json.loads(document, object_pairs_hook=unique_object, parse_constant=reject_constant, parse_float=finite_float)
    if not isinstance(report, dict) or type(report.get("schema_version")) is not int or report["schema_version"] != 1:
        raise ValueError("expected comparison JSON with schema_version 1")
    fixtures = rows(report["fixtures"], "comparison fixtures")
    digests = fixture_digests(report, fixtures)
    validate_checkpoints(report, gate, fixtures)
    if "alert_coverage" in report:
        validate_alert_coverage(report["alert_coverage"], fixtures)
    paths = {f["path"] for f in fixtures}
    if "timeline" in report:
        if "timeline_policy" in report:
            raise ValueError("comparison records both an inline timeline and a timeline policy")
        validate_timeline(report["timeline"], paths)
    if "timeline_policy" in report:
        policy = report["timeline_policy"]
        passed(policy, "timeline policy")
        seen = set()
        for check in rows(policy["checks"], "timeline policy checks"):
            identity = validate_timeline(check, paths, policy=True)
            if identity in seen:
                raise ValueError("duplicate timeline policy check for the same fixture, alert and labels")
            seen.add(identity)
    if "bundle_coverage" in report:
        coverage = report["bundle_coverage"]
        passed(coverage, "bundle coverage")
        for check in rows(coverage["checks"], "bundle coverage checks"):
            detail = check["coverage"]
            if detail["gate"] is not None:
                passed(detail["gate"], "sample gap gate")
            if "required_metrics" in detail:
                passed(detail["required_metrics"], "required metrics")
                if detail["required_metrics"]["missing"] != []:
                    raise ValueError("bundle coverage records missing required metrics")
    return report, digests


def read_stage(path, name, expected_rules, stage_number):
    try:
        with open_candidate_archive(path) as archive:
            archive.require_evidence()
            row = select_candidate(archive.manifest["candidates"], name)
            if expected_rules is not None and row["rules"] != expected_rules:
                raise ValueError(f"candidate {name!r} has different rule SHA-256 digests or rule-file order")
            for _ in archive.read_rules(row):
                pass
            archive.read_evidence(row, "markdown")
            gate = archive.manifest["gate"]
            comparison, digests = checked_comparison(archive.read_evidence(row, "json"), gate)
            stage = {"archive": str(path), "gate": gate, "evidence_sha256": row["evidence"], "comparison": comparison}
            return row, stage, digests
    except (KeyError, TypeError, AttributeError, RecursionError) as exc:
        raise ValueError(f"stage {stage_number}, archive {str(path)!r}: malformed comparison evidence ({exc})") from exc
    except (OSError, ValueError) as exc:
        raise ValueError(f"stage {stage_number}, archive {str(path)!r}: {exc}") from exc


def build_candidate_review(archive, name, previous_archives):
    """Verify the selected rules and comparisons, preserving the supplied stage order."""
    previous = list(previous_archives)
    selected, final_stage, final_digests = read_stage(archive, name, None, len(previous) + 1)
    stages, digests_by_stage = [], []
    for index, path in enumerate(previous, 1):
        _, stage, digests = read_stage(path, selected["name"], selected["rules"], index)
        stages.append(stage)
        digests_by_stage.append(digests)
    stages.append(final_stage)
    digests_by_stage.append(final_digests)

    seen, shared = set(), set()
    unverified = 0
    for digests in digests_by_stage:
        unverified += digests.count(None)
        known = {digest for digest in digests if digest is not None}
        shared.update(seen & known)
        seen.update(known)
    status = "overlap" if shared else "unknown" if unverified else "distinct"
    return {
        "schema_version": 1, "candidate": selected["name"], "rule_sha256": selected["rules"], "stages": stages,
        "fixture_overlap": {"status": status, "shared_sha256": sorted(shared), "unverified_count": unverified},
    }
