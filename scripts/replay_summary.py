"""Publish the comparison step summary and its validated Action output values."""

import json
from pathlib import Path
import sys


SCRIPTS = Path(__file__).resolve().parent
sys.path[:0] = [str(SCRIPTS), str(SCRIPTS.parent)]
from incident_to_promtool import as_duration, coverage_failures, markdown_code, markdown_text, timeline_passed
from step_summary import append_step_summary, excerpt, fit_summary


def action_values(report, timeline_mode, coverage_enabled):
    count = report["summary"]["newly_failed"]
    if type(count) is not int or count < 0:
        raise ValueError("invalid newly failed checkpoint count")
    timing = None
    if timeline_mode == "policy":
        timing = report["timeline_policy"]["passed"]
    elif timeline_mode == "single":
        timeline = report["timeline"]
        timing = timeline["passed"] if "passed" in timeline else timeline["gate"]["passed"]
    coverage = report["bundle_coverage"]["passed"] if coverage_enabled else None
    if (timeline_mode != "disabled" and type(timing) is not bool) or (coverage_enabled and type(coverage) is not bool):
        raise ValueError("invalid gate verdict")
    return count, timing, coverage


def identifier(value):
    return markdown_code(excerpt(value, 180))


def failure_examples(report):
    kind = "newly_failed" if report["summary"]["newly_failed"] else "still_failing"
    first = next((
        (fixture["path"], change)
        for fixture in report["fixtures"] for change in fixture["changes"] if change["change"] == kind
    ), None)
    if first:
        path, change = first
        label = "Newly failed checkpoint" if kind == "newly_failed" else "Still failing checkpoint"
        yield (f"\n{label} in {identifier(path)} for {identifier(change['alertname'])}, "
               f"group {change['group']} at {as_duration(change['offset_ms'])}.")
    checks = report.get("timeline_policy", {}).get("checks", ())
    if "timeline" in report:
        checks = (report["timeline"],)
    for check in checks:
        if not timeline_passed(check):
            limits = []
            if (delay := check.get("gate")) and not delay["passed"]:
                limits.append(f"maximum delay {as_duration(delay['max_delay_ms'])}")
            if (deadline := check.get("deadline_gate")) and not deadline["passed"]:
                limits.append(f"fire by {as_duration(deadline['fire_by_ms'])}")
            yield (f"\nTiming failure in {identifier(check['fixture_path'])} for {identifier(check['alertname'])} "
                   f"({', '.join(limits)}).")
            break
    for check in report.get("bundle_coverage", {}).get("checks", ()):
        if reasons := coverage_failures(check["coverage"]):
            detail = markdown_text(excerpt(" ".join(reasons), 750))
            yield f"\nCoverage failure in {identifier(check['path'])}. {detail}"
            break


def compact_summary(report, timing, coverage, budget):
    counts, gate = report["summary"], report["gate"]
    before, after = counts["before"], counts["after"]
    header = [
        "## Prometheus alert comparison",
        f"Checkpoints matched before {before['matched']}/{before['total']} and after {after['matched']}/{after['total']}.",
        f"{counts['newly_failed']} newly failed, {counts['fixed']} fixed, {counts['still_failing']} still failing.",
    ]
    gates = [(f"Checkpoint gate ({gate['mode']})", gate["passed"])]
    if timing is not None:
        gates.append(("Timing policy" if "timeline_policy" in report else "Timing gate", timing))
    if coverage is not None:
        gates.append(("Bundle sample coverage", coverage))
    header.extend(f"{label} **{'Passed' if passed else 'Failed'}**" for label, passed in gates)
    if commits := report.get("commits"):
        header.append(f"Compared commits `{commits['before']}` and `{commits['after']}`.")
    if commit := report.get("fixture_commit"):
        header.append(f"Fixtures from commit `{commit}`.")
    return fit_summary(budget, "\n\n".join(header), failure_examples(report))


def main():
    markdown, machine, destination, timeline_mode, coverage_enabled = sys.argv[1:]
    with open(machine, encoding="utf-8") as source:
        report = json.load(source)
    count, timing, coverage = action_values(report, timeline_mode, coverage_enabled == "1")
    append_step_summary(Path(destination), Path(markdown), lambda budget: compact_summary(report, timing, coverage, budget))
    print(count, "-" if timing is None else str(timing).lower(), "-" if coverage is None else str(coverage).lower())


if __name__ == "__main__":
    try:
        main()
    except (KeyError, OSError, TypeError, ValueError):
        sys.exit(1)
