"""Publish the comparison, its local replay command, and failed checks."""

import json
from itertools import chain
import os
from pathlib import Path
import sys


SCRIPTS = Path(__file__).resolve().parent
sys.path[:0] = [str(SCRIPTS), str(SCRIPTS.parent)]
from incident_to_promtool import (
    alert_coverage_result, as_duration, coverage_failures, markdown_code, markdown_text, timeline_alert_label,
    timeline_passed,
)
from replay_annotations import (
    distinct_instance_failure, emit_replay_annotations, instance_failure, quiet_failure, refire_failure, resolution_failure,
)
from replay_command import write_replay_script
from step_summary import REPORT_OUTPUTS, append_step_summary, excerpt, fit_summary


def action_values(report, timeline_mode, coverage_enabled, alert_mode):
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
    alert = None
    if alert_mode:
        alert = report["alert_coverage"]["passed"]
        if type(alert) is not bool or report["alert_coverage"]["mode"] != alert_mode:
            raise ValueError("invalid alert coverage verdict")
    return count, timing, coverage, alert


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
            detail = f" ({', '.join(limits)})." if limits else "."
            if (quiet := check.get("quiet_gate")) and not quiet["passed"]:
                detail += " " + quiet_failure(quiet)
            if (resolution := check.get("resolution_gate")) and not resolution["passed"]:
                detail += " " + resolution_failure(resolution, as_duration(check["end_offset_ms"]))
            if (refires := check.get("refire_gate")) and not refires["passed"]:
                detail += " " + refire_failure(refires, as_duration(check["end_offset_ms"]))
            if (instances := check.get("instance_gate")) and not instances["passed"]:
                detail += " " + instance_failure(instances)
            if (distinct := check.get("distinct_instance_gate")) and not distinct["passed"]:
                detail += " " + markdown_text(distinct_instance_failure(distinct))
            alert = identifier(timeline_alert_label(check))
            yield f"\nTiming failure in {identifier(check['fixture_path'])} for {alert}{detail}"
            break
    for check in report.get("bundle_coverage", {}).get("checks", ()):
        if reasons := coverage_failures(check["coverage"]):
            detail = markdown_text(excerpt(" ".join(reasons), 750))
            yield f"\nCoverage failure in {identifier(check['path'])}. {detail}"
            break
    for check in report.get("alert_coverage", {}).get("checks", ()):
        if check["status"] != "covered":
            yield f"\n{alert_coverage_result(check)} for {identifier(check['alertname'])}."
            break


def compact_summary(report, timing, coverage, budget, reproduction):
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
    if alert := report.get("alert_coverage"):
        gates.append((f"Alert coverage ({alert['mode']})", alert["passed"]))
    header.extend(f"{label} **{'Passed' if passed else 'Failed'}**" for label, passed in gates)
    if commits := report.get("commits"):
        header.append(f"Compared commits `{commits['before']}` and `{commits['after']}`.")
    if commit := report.get("fixture_commit"):
        header.append(f"Fixtures from commit `{commit}`.")
    rows = failure_examples(report)
    footer = REPORT_OUTPUTS
    if reproduction:
        rows = chain(rows, ("\n" + reproduction,))
        footer += " The local replay script is available from `replay-script-path`."
    return fit_summary(budget, "\n\n".join(header), rows, footer=footer)


def main():
    markdown, machine, junit, timeline_mode, coverage_enabled, alert_mode, annotations, inputs_archive = sys.argv[1:9]
    with open(machine, encoding="utf-8") as source:
        report = json.load(source)
    count, timing, coverage, alert = action_values(report, timeline_mode, coverage_enabled == "1", alert_mode)
    markdown_path = Path(markdown)
    script_path = markdown_path.with_name("replay.sh")
    reproduction = write_replay_script(
        script_path, sys.argv[9:], report, installed_promtool=not os.environ.get("INCIDENT_PROMTOOL_PATH"),
        archive_working_inputs=bool(inputs_archive),
    )
    failed = not report["gate"]["passed"] or timing is False or coverage is False or alert is False
    if failed:
        with markdown_path.open("a", encoding="utf-8") as output:
            print("\n" + reproduction.rstrip("\n"), file=output)
    append_step_summary(
        Path(os.environ["GITHUB_STEP_SUMMARY"]), markdown_path,
        lambda budget: compact_summary(report, timing, coverage, budget, reproduction if failed else None),
    )
    if annotations == "true" and failed:
        emit_replay_annotations(report, Path.cwd(), Path(os.environ.get("GITHUB_WORKSPACE") or "."))
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as outputs:
        print(f"report-path={markdown}", f"json-report-path={machine}", f"junit-report-path={junit}",
              f"replay-script-path={script_path}", f"newly-failed={count}", sep="\n", file=outputs)
        if inputs_archive:
            print(f"fixture-inputs-archive-path={inputs_archive}", file=outputs)
        if timing is not None:
            print(f"timeline-passed={str(timing).lower()}", file=outputs)
        if coverage is not None:
            print(f"bundle-coverage-passed={str(coverage).lower()}", file=outputs)
        if alert is not None:
            print(f"alert-coverage-passed={str(alert).lower()}", file=outputs)


if __name__ == "__main__":
    try:
        main()
    except (KeyError, OSError, TypeError, ValueError):
        sys.exit(1)
