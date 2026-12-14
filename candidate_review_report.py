"""Render one candidate's recorded comparisons across passing archives."""

from candidate_reports import TIMING_REQUIREMENTS, distinct_summary, timeline_checks, timing_requirement, verdict
from incident_to_promtool import (
    as_duration, format_instance_peak, markdown_code, resolution_result, timeline_alert_label, timeline_passed,
)


def code(value):
    # Keep control bytes and surrogate-escaped filesystem names printable on stdout.
    value = "".join(ch if ch.isprintable() or ch in "\r\n" else ascii(ch)[1:-1] for ch in value)
    return markdown_code(value)


def matched(counts):
    return f"{counts['matched']}/{counts['total']}"


def timing_summary(comparison):
    checks = timeline_checks(comparison)
    if "timeline_policy" in comparison:
        passed = sum(timeline_passed(check) for check in checks)
        return f"Policy {passed}/{len(checks)} checks passed"
    if not checks:
        return "No timing checks recorded"
    check = checks[0]
    if any(key in check for key in TIMING_REQUIREMENTS):
        return f"Timeline limits {verdict(timeline_passed(check)).lower()}"
    return "Timeline observed only"


def timing_row(stage, check):
    limits = [timing_requirement(key, check[key]) for key in TIMING_REQUIREMENTS if key in check]
    resolutions = {row["group"]: row for row in check.get("resolution_gate", {}).get("groups", ())}
    refires = {row["group"]: row for row in check.get("refire_gate", {}).get("groups", ())}
    peaks = {row["group"]: row for row in check.get("instance_gate", {}).get("groups", ())}
    distinct = {row["group"]: row for row in check.get("distinct_instance_gate", {}).get("groups", ())}
    observations = []
    for group in check["groups"]:
        number = group["group"]
        first = group["after"]["first_firing_offset_ms"]
        details = []
        if quiet := check.get("quiet_gate"):
            details.append(f"quiet through {as_duration(quiet['quiet_through_ms'])}")
        details.append(f"first observed firing at {as_duration(first)}" if first is not None else "no firing observed")
        if number in resolutions:
            details.append(resolution_result(resolutions[number]).lower())
        if number in refires:
            count = refires[number]["after_refires"]
            details.append("no firing through the check's end" if count is None else
                           f"{count} {'refire' if count == 1 else 'refires'}")
        if number in peaks:
            details.append(f"peak firing instances {format_instance_peak(peaks[number])}")
        if number in distinct:
            details.append(f"distinct firing instances {distinct_summary(distinct[number])}")
        observations.append(f"Group {number} — {', '.join(details)}")
    fixture = code(check["fixture_path"])
    alert = code(timeline_alert_label(check))
    window = f"{as_duration(check['start_offset_ms'])}–{as_duration(check['end_offset_ms'])}"
    return (f"| {stage} | {fixture}<br>{alert} | {window} | {', '.join(limits) or 'Observed only'} "
            f"| {'<br>'.join(observations) or 'No groups recorded'} |")


def render_candidate_review(review):
    stages = review["stages"]
    lines = [
        "## Candidate review", "",
        f"{code(review['candidate'])} passed in {len(stages)} recorded comparisons with the same ordered rule files.", "",
        "| Stage | Archive | Checkpoint gate | Candidate checkpoints matched | Recorded timing |",
        "| ---: | --- | --- | ---: | --- |",
    ]
    fixtures = []
    alert_rows = []
    timing = []
    has_quiet = False
    for index, stage in enumerate(stages, 1):
        comparison = stage["comparison"]
        counts = comparison["summary"]["after"]
        gate = stage["gate"]
        result = f"{code(gate)} {verdict(comparison['gate']['passed']).lower()}"
        if gate == "regressions":
            result += f" ({counts['total'] - counts['matched']} still failing)"
        lines.append(f"| {index} | {code(stage['archive'])} | {result} | {matched(counts)} | {timing_summary(comparison)} |")
        for fixture in comparison["fixtures"]:
            fixtures.append(f"| {index} | {code(fixture['path'])} | {matched(fixture['after'])} |")
        if coverage := comparison.get("alert_coverage"):
            for check in coverage["checks"]:
                alert_rows.append(
                    f"| {index} | {code(coverage['mode'])} | {code(check['alertname'])} | {check['rule_count']} "
                    f"| {check['checkpoints']} | {check['positive_checkpoints']} |"
                )
        for check in timeline_checks(comparison):
            timing.append(timing_row(index, check))
            has_quiet |= "quiet_gate" in check

    lines.extend(["", "### Fixtures", "", "| Stage | Incident fixture | Candidate checkpoints matched |",
                  "| ---: | --- | ---: |", *fixtures, ""])
    overlap = review["fixture_overlap"]
    if overlap["status"] == "overlap":
        shared = ", ".join(map(code, overlap["shared_sha256"]))
        lines.append(f"Fixture overlap detected. Fixture SHA-256 {shared} occurred in multiple stages.")
    elif overlap["status"] == "distinct":
        lines.append("No recorded fixture SHA-256 is shared across stages.")
    else:
        lines.append("Fixture overlap across stages is unknown.")
    if missing := overlap["unverified_count"]:
        lines.append(f"{missing} fixture {'entry lacks' if missing == 1 else 'entries lack'} a recorded SHA-256.")
    if alert_rows:
        lines.extend(["", "### Alert coverage", "",
                      "| Stage | Mode | Alert | Alert rules | Checkpoints | Positive checkpoints |",
                      "| ---: | --- | --- | ---: | ---: | ---: |", *alert_rows])
    if timing:
        span = ("Quiet checks cover every evaluation from 0s through the stated quiet limit, inclusive."
                if has_quiet else "Timing gates evaluate from 0s through the window's end.")
        lines.extend(["", "### Candidate timing", "",
                      f"First firing is shown within each window. {span}", "",
                      "| Stage | Fixture and alert | Observation window | Configured limits | Candidate observations |",
                      "| ---: | --- | --- | --- | --- |", *timing])
    lines.extend(["", "### Rule files in replay order", ""])
    lines.extend(f"{index}. SHA-256 {code(digest)}" for index, digest in enumerate(review["rule_sha256"], 1))
    return "\n".join(lines) + "\n"
