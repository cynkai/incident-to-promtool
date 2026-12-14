"""Markdown and JUnit reports for named alert rule candidates."""

from collections import defaultdict
from xml.etree import ElementTree

from incident_to_promtool import (
    TIMELINE_GATE_KEYS, XML_INVALID, alert_coverage_result, as_duration, comparison_junit_suites, format_instance_peak,
    format_refire_count, format_timeline_shift, format_varying_labels, markdown_code, quiet_result, refire_result,
    resolution_result, serialize_junit, timeline_alert_label, timeline_passed,
)

TIMING_REQUIREMENTS = {
    "gate": ("Max delay", "max_delay_ms"),
    "deadline_gate": ("Fire by", "fire_by_ms"),
    "resolution_gate": ("Resolve by", "resolve_by_ms"),
    "refire_gate": ("Max refires", "max_refires"),
    "quiet_gate": ("Quiet through", "quiet_through_ms"),
    "instance_gate": ("Max firing instances", "max_firing_instances"),
    "distinct_instance_gate": ("Max distinct instances", "max_distinct_instances"),
}


def timing_requirement(key, gate):
    label, field = TIMING_REQUIREMENTS[key]
    value = as_duration(gate[field]) if field.endswith("_ms") else gate[field]
    return f"{label} {value}"


def instance_observation(group, kind="firing"):
    if group["status"] == "passed":
        return "Passed"
    offset = as_duration(group["first_excess_offset_ms"])
    return f"First exceeded at {offset} ({group['first_excess_count']} {kind})"


def distinct_summary(group, side="after"):
    total = str(group[f"{side}_distinct"])
    keys = group[f"{side}_varying_labels"]
    return f"{total} (varying labels {format_varying_labels(keys)})" if keys else total


def verdict(passed):
    return "Passed" if passed else "Failed"


def timeline_checks(comparison):
    if "timeline" in comparison:
        return (comparison["timeline"],)
    return comparison.get("timeline_policy", {}).get("checks", ())


def table_row(cells):
    print("| " + " | ".join(map(str, cells)) + " |")


def print_blocking_checkpoints(candidates):
    blocked = [candidate for candidate in candidates if not candidate["comparison"]["gate"]["passed"]]
    if not blocked:
        return
    print("\n### First blocking checkpoint per candidate\n")
    print("Use `--json-report FILE` for the full checkpoint diagnostics.\n")
    print("| Candidate | Incident fixture | Group | Alert | Offset | Change |")
    print("| --- | --- | ---: | --- | --- | --- |")
    for candidate in blocked:
        comparison = candidate["comparison"]
        # A failed regressions gate always has a newly failed checkpoint.
        kind = "newly_failed" if comparison["summary"]["newly_failed"] else "still_failing"
        path, change = next(
            (fixture["path"], change) for fixture in comparison["fixtures"] for change in fixture["changes"]
            if change["change"] == kind
        )
        table_row([
            markdown_code(candidate["name"]), markdown_code(path), change["group"], markdown_code(change["alertname"]),
            as_duration(change["offset_ms"]), "Newly failed" if kind == "newly_failed" else "Still failing",
        ])


def print_blocking_alert_coverage(candidates):
    blockers = []
    for candidate in candidates:
        coverage = candidate["comparison"]["alert_coverage"]
        if coverage["passed"]:
            continue
        check = next(row for row in coverage["checks"] if row["status"] != "covered")
        blockers.append([
            markdown_code(candidate["name"]), markdown_code(check["alertname"]), check["rule_count"],
            check["checkpoints"], check["positive_checkpoints"], alert_coverage_result(check),
        ])
    if not blockers:
        return
    print("\n### First alert coverage failure per candidate\n")
    print("Use `--json-report FILE` for all alert names and their incident fixtures.\n")
    print("| Candidate | Alert | Alert rules | Checkpoints | Positive checkpoints | Result |")
    print("| --- | --- | ---: | ---: | ---: | --- |")
    for row in blockers:
        table_row(row)


def first_timing_blocker(comparison):
    for check in timeline_checks(comparison):
        for key in TIMELINE_GATE_KEYS:
            gate = check.get(key)
            if not gate or gate["passed"]:
                continue
            group = next((row for row in gate["groups"] if row["status"] not in ("passed", "no_baseline")), None)
            end = as_duration(check["end_offset_ms"])
            if group is None:
                observation = f"No baseline firing through {end} in any selected group"
            elif group["status"] == "missing_after":
                observation = f"No candidate firing through {end}"
            elif key == "gate":
                observation = f"First firing shifted {format_timeline_shift(group['first_firing_delta_ms'])}"
            elif key == "deadline_gate":
                observation = f"First fired at {as_duration(group['after_first_firing_offset_ms'])}"
            elif key == "resolution_gate":
                observation = resolution_result(group)
            elif key == "quiet_gate":
                observation = quiet_result(group)
            elif key == "instance_gate":
                observation = f"{instance_observation(group)}. Peak {format_instance_peak(group)}"
            elif key == "distinct_instance_gate":
                observation = f"{instance_observation(group, 'distinct')}. Total {distinct_summary(group)}"
            else:
                observation = f"{group['after_refires']} observed. {refire_result(group)}"
            return (
                markdown_code(check["fixture_path"]), markdown_code(timeline_alert_label(check)),
                group["group"] if group is not None else "—", timing_requirement(key, gate), observation,
            )
    return None


def print_blocking_timing_checks(candidates):
    blockers = []
    for candidate in candidates:
        blocker = first_timing_blocker(candidate["comparison"])
        if blocker:
            blockers.append((markdown_code(candidate["name"]), *blocker))
    if not blockers:
        return
    print("\n### First blocking timing check per candidate\n")
    print("Checks follow policy order. Offsets are measured from the start of the test group.\n")
    print("| Candidate | Incident fixture | Alert | Group | Requirement | Observation |")
    print("| --- | --- | --- | ---: | --- | --- |")
    for row in blockers:
        table_row(row)


def baseline_resolution(group):
    resolved = group["before_resolved_offset_ms"]
    if resolved is not None:
        return as_duration(resolved)
    return "Still firing at end" if group["before_last_firing_offset_ms"] is not None else "No firing observed"


def print_timing_observations(candidates):
    checks = [check for candidate in candidates for check in timeline_checks(candidate["comparison"])]
    has_resolution = any("resolution_gate" in check for check in checks)
    has_refires = any("refire_gate" in check for check in checks)
    has_instances = any("instance_gate" in check for check in checks)
    has_distinct = any("distinct_instance_gate" in check for check in checks)
    title = "First observed firing and final resolution" if has_resolution else "First observed firing"
    if has_refires:
        title = "First firing, final resolution and refires" if has_resolution else "First observed firing and refires"
    if has_distinct:
        title = "Alert timing and distinct firing instances"
    elif has_instances:
        title = "Alert timing and peak firing instances"
    print(f"\n### {title}\n")
    print("Times are offsets from each test group's start.\n")
    if has_refires:
        print("Refires count new firing episodes after a quiet evaluation from 0s through each check's end.\n")
    if has_instances:
        print("A peak is the maximum number of distinct alert label sets firing at one evaluation. "
              "Its offset marks the first time that count was reached.\n")
    if has_distinct:
        print("Each distinct total counts a firing label set once across the whole check, even if it fires again.\n")
    headers = ["Candidate", "Incident fixture", "Alert", "Group", "Observation window",
               "Baseline first firing", "Candidate first firing"]
    if has_resolution:
        headers.append("Baseline final resolution")
    if has_refires:
        headers.append("Refires (baseline → candidate)")
    if has_instances:
        headers.append("Peak firing instances (baseline → candidate)")
    if has_distinct:
        headers.append("Distinct instances (baseline → candidate)")
    headers.append("Timing checks")
    table_row(headers)
    separators = ["---"] * len(headers)
    separators[3] = "---:"
    table_row(separators)
    labels = {
        "passed": "Passed", "late": "Late", "delayed": "Delay exceeded",
        "missing_after": "No candidate firing", "no_baseline": "No baseline firing",
    }
    for candidate in candidates:
        for check in timeline_checks(candidate["comparison"]):
            results = defaultdict(list)
            baseline_resolutions = {}
            refire_counts = {}
            peaks = {}
            totals = {}
            for key, limit_key, label in (
                ("gate", "max_delay_ms", "Max delay"), ("deadline_gate", "fire_by_ms", "Fire by"),
            ):
                if gate := check.get(key):
                    limit = as_duration(gate[limit_key])
                    for group in gate["groups"]:
                        results[group["group"]].append(f"{label} {limit} ({labels[group['status']]})")
            if resolution := check.get("resolution_gate"):
                limit = as_duration(resolution["resolve_by_ms"])
                for group in resolution["groups"]:
                    baseline_resolutions[group["group"]] = baseline_resolution(group)
                    results[group["group"]].append(f"Resolve by {limit} — {resolution_result(group)}")
            if gate := check.get("refire_gate"):
                for group in gate["groups"]:
                    number = group["group"]
                    before = format_refire_count(group["before_refires"])
                    after = format_refire_count(group["after_refires"])
                    refire_counts[number] = f"{before} → {after}"
                    results[number].append(f"Max refires {gate['max_refires']} — {refire_result(group)}")
            if gate := check.get("quiet_gate"):
                limit = as_duration(gate["quiet_through_ms"])
                for group in gate["groups"]:
                    results[group["group"]].append(f"Quiet through {limit} — {quiet_result(group)}")
            for key, kind, cells, render in (
                ("instance_gate", "firing", peaks, format_instance_peak),
                ("distinct_instance_gate", "distinct", totals, distinct_summary),
            ):
                if not (gate := check.get(key)):
                    continue
                limit = timing_requirement(key, gate)
                for group in gate["groups"]:
                    number = group["group"]
                    cells[number] = f"{render(group, 'before')} → {render(group)}"
                    results[number].append(f"{limit} — {instance_observation(group, kind)}")
            window = f"{as_duration(check['start_offset_ms'])}–{as_duration(check['end_offset_ms'])}"
            alert = markdown_code(timeline_alert_label(check))
            for group in check["groups"]:
                offsets = (group[side]["first_firing_offset_ms"] for side in ("before", "after"))
                observed = [as_duration(offset) if offset is not None else "Not observed" for offset in offsets]
                if has_resolution:
                    observed.append(baseline_resolutions.get(group["group"], "Not checked"))
                if has_refires:
                    observed.append(refire_counts.get(group["group"], "Not checked"))
                if has_instances:
                    observed.append(peaks.get(group["group"], "Not checked"))
                if has_distinct:
                    observed.append(totals.get(group["group"], "Not checked"))
                table_row([
                    markdown_code(candidate["name"]), markdown_code(check["fixture_path"]), alert,
                    group["group"], window, *observed, "<br>".join(results[group["group"]]) or "Not checked",
                ])


def print_sweep_summary(sweep, candidates):
    print("## Prometheus alert parameter sweep\n")
    if "field" in sweep:
        print(f"Tested {markdown_code(sweep['field'])} for alert {markdown_code(sweep['alertname'])}. "
              "Rows follow the supplied value order.\n")
        if sweep["passing_values"]:
            values = ", ".join(map(markdown_code, sweep["passing_values"]))
            print(f"**Values that passed every configured gate across all fixtures** {values}.\n")
        else:
            print("**No tested value passed every configured gate across all fixtures.**\n")
        return

    row_field, column_field = sweep["fields"]
    print(f"Tested {markdown_code(row_field)} (rows) and {markdown_code(column_field)} (columns) "
          f"for alert {markdown_code(sweep['alertname'])}. Both axes follow the supplied value order.\n")
    rows = {}
    for candidate in candidates:
        values = candidate["parameter_values"]
        row = rows.setdefault(values[row_field], {})
        row[values[column_field]] = "PASS" if candidate["passed"] else "FAIL"
    # Every row tests the same column values in the requested order.
    columns = list(next(iter(rows.values())))
    table_row([f"{markdown_code(row_field)} ↓ / {markdown_code(column_field)} →", *map(markdown_code, columns)])
    table_row(["---"] * (len(columns) + 1))
    for label, results in rows.items():
        table_row([markdown_code(label), *(results[column] for column in columns)])
    print()
    if sweep["passing_combinations"]:
        pairs = (f"{row_field}={pair[row_field]}, {column_field}={pair[column_field]}"
                 for pair in sweep["passing_combinations"])
        print("**Combinations that passed every configured gate across all fixtures** "
              f"{', '.join(map(markdown_code, pairs))}.\n")
    else:
        print("**No tested combination passed every configured gate across all fixtures.**\n")


def print_candidate_report(report):
    candidates = report["candidates"]
    baseline = candidates[0]["comparison"]["summary"]["before"]
    mode = candidates[0]["comparison"]["gate"]["mode"]
    paths = ", ".join(map(markdown_code, report["baseline_rule_files"]))
    sweep = report.get("sweep")
    archive = report.get("candidate_archive")
    if sweep:
        print_sweep_summary(sweep, candidates)
        joint = "fields" in sweep
        overall = "Overall result for all tested combinations" if joint else "Overall result for all tested values"
        label = "Tested combination" if joint else "Tested value"
    else:
        print("## Prometheus alert rule candidates\n")
        if archive:
            count = archive["candidate_count"]
            print(f"Replayed {len(candidates)} of {count} previously passing "
                  f"candidate{'s' if count != 1 else ''} from {markdown_code(archive['path'])}. "
                  f"The original checkpoint gate was {markdown_code(archive['gate'])}.\n")
            if original_sweep := archive.get("sweep"):
                fields = " and ".join(map(markdown_code, original_sweep["fields"]))
                print(f"The original sweep varied {fields} for alert {markdown_code(original_sweep['alertname'])}.\n")
        overall = "Overall result"
        label = "Candidate"
    print(f"Baseline rules {paths} matched {baseline['matched']}/{baseline['total']} checkpoints.\n")
    gate_label = "Current checkpoint gate" if archive else "Checkpoint gate"
    print(f"{gate_label} {markdown_code(mode)}. {overall} **{verdict(report['passed'])}**.\n")
    headers = [label, "Checkpoints matched", "Newly failed", "Fixed", "Checkpoint gate"]
    coverage = candidates[0]["comparison"].get("alert_coverage")
    if coverage:
        headers.append(f"Alert coverage ({markdown_code(coverage['mode'])})")
    has_timing = any(timeline_checks(row["comparison"]) for row in candidates)
    if has_timing:
        headers.append("Timing gate")
    headers.append("Overall")
    table_row(headers)
    table_row(["---"] * len(headers))
    for candidate in candidates:
        comparison = candidate["comparison"]
        summary = comparison["summary"]
        after = summary["after"]
        cells = [
            markdown_code(candidate["name"]), f"{after['matched']}/{after['total']}",
            summary["newly_failed"], summary["fixed"], verdict(comparison["gate"]["passed"]),
        ]
        if coverage:
            result = comparison["alert_coverage"]
            covered = sum(row["status"] == "covered" for row in result["checks"])
            cells.append(f"{verdict(result['passed'])} ({covered}/{len(result['checks'])})")
        if has_timing:
            checks = timeline_checks(comparison)
            cells.append(verdict(all(map(timeline_passed, checks))) if checks else "Not checked")
        table_row([*cells, verdict(candidate["passed"])])
    print_blocking_checkpoints(candidates)
    if coverage:
        print_blocking_alert_coverage(candidates)
    if has_timing:
        print_blocking_timing_checks(candidates)
        print_timing_observations(candidates)


def candidate_junit_report(fixtures, report):
    root = ElementTree.Element("testsuites", name="incident-to-promtool")
    totals = dict.fromkeys(("tests", "failures", "errors", "skipped"), 0)
    for index, candidate in enumerate(report["candidates"], start=1):
        comparison = comparison_junit_suites(fixtures, candidate["comparison"])
        # The ordinal keeps identities distinct even when names contain path separators or invalid XML characters.
        name = candidate["name"]
        if sweep := report.get("sweep"):
            if "field" in sweep:
                name = f"{sweep['field']}={name}"
            name = f"{sweep['alertname']}, {name}"
        name = XML_INVALID.sub("\ufffd", name)
        prefix = f"Candidate {index} ({name}) / "
        for suite in comparison:
            suite.set("name", prefix + suite.attrib["name"])
            for case in suite.iter("testcase"):
                case.set("classname", prefix + case.attrib["classname"])
            root.append(suite)
        for key in totals:
            totals[key] += int(comparison.attrib[key])
    root.attrib.update({key: str(value) for key, value in totals.items()})
    return serialize_junit(root)
