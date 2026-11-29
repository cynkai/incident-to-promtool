"""Markdown and JUnit reports for named alert rule candidates."""

from collections import defaultdict
from xml.etree import ElementTree

from incident_to_promtool import (
    XML_INVALID, as_duration, comparison_junit_suites, markdown_code, serialize_junit, timeline_passed,
)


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


def print_first_firings(candidates):
    print("\n### First observed firing\n")
    print("Times are offsets from each test group's start.\n")
    print("| Candidate | Incident fixture | Alert | Group | Observation window | Baseline first firing "
          "| Candidate first firing | Timing checks |")
    print("| --- | --- | --- | ---: | --- | --- | --- | --- |")
    labels = {
        "passed": "Passed", "late": "Late", "delayed": "Delay exceeded",
        "missing_after": "No candidate firing", "no_baseline": "No baseline firing",
    }
    for candidate in candidates:
        for check in timeline_checks(candidate["comparison"]):
            results = defaultdict(list)
            for key, limit_key, label in (
                ("gate", "max_delay_ms", "Max delay"), ("deadline_gate", "fire_by_ms", "Fire by"),
            ):
                if gate := check.get(key):
                    limit = as_duration(gate[limit_key])
                    for group in gate["groups"]:
                        results[group["group"]].append(f"{label} {limit} ({labels[group['status']]})")
            window = f"{as_duration(check['start_offset_ms'])}–{as_duration(check['end_offset_ms'])}"
            for group in check["groups"]:
                offsets = (group[side]["first_firing_offset_ms"] for side in ("before", "after"))
                observed = [as_duration(offset) if offset is not None else "Not observed" for offset in offsets]
                table_row([
                    markdown_code(candidate["name"]), markdown_code(check["fixture_path"]), markdown_code(check["alertname"]),
                    group["group"], window, *observed, "<br>".join(results[group["group"]]) or "Not checked",
                ])


def print_candidate_report(report):
    candidates = report["candidates"]
    baseline = candidates[0]["comparison"]["summary"]["before"]
    mode = candidates[0]["comparison"]["gate"]["mode"]
    paths = ", ".join(map(markdown_code, report["baseline_rule_files"]))
    print("## Prometheus alert rule candidates\n")
    print(f"Baseline rules {paths} matched {baseline['matched']}/{baseline['total']} checkpoints.\n")
    print(f"Checkpoint gate {markdown_code(mode)}. Overall result **{verdict(report['passed'])}**.\n")
    headers = ["Candidate", "Checkpoints matched", "Newly failed", "Fixed", "Checkpoint gate"]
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
        if has_timing:
            checks = timeline_checks(comparison)
            cells.append(verdict(all(map(timeline_passed, checks))) if checks else "Not checked")
        table_row([*cells, verdict(candidate["passed"])])
    print_blocking_checkpoints(candidates)
    if has_timing:
        print_first_firings(candidates)


def candidate_junit_report(fixtures, report):
    root = ElementTree.Element("testsuites", name="incident-to-promtool")
    totals = dict.fromkeys(("tests", "failures", "errors", "skipped"), 0)
    for index, candidate in enumerate(report["candidates"], start=1):
        comparison = comparison_junit_suites(fixtures, candidate["comparison"])
        # The ordinal keeps identities distinct even when names contain path separators or invalid XML characters.
        name = XML_INVALID.sub("\ufffd", candidate["name"])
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
