"""Render blocking comparison findings as bounded GitHub Actions annotations."""

from itertools import zip_longest
from pathlib import Path

from action_annotations import (
    ANNOTATION_LIMIT, checkout_prefix, committed_location, emit_error, log_excerpt, working_location,
)
from incident_to_promtool import (
    alert_coverage_result, as_duration, coverage_failures, coverage_passed, timeline_alert_label, timeline_passed,
)
from prometheus_rules import promql_label_name


def checkpoint_findings(report):
    if report["gate"]["passed"]:
        return
    kinds = ["newly_failed"]
    if report["gate"]["mode"] == "strict":
        kinds.append("still_failing")
    bundles = (report["bundle"],) if "bundle" in report else report.get("bundles", ())
    for kind in kinds:
        status = "Newly failed" if kind == "newly_failed" else "Still failing"
        for index, fixture in enumerate(report["fixtures"]):
            path = bundles[index]["path"] if bundles else fixture["path"]
            for change in fixture["changes"]:
                if change["change"] != kind:
                    continue
                alert = log_excerpt(change["alertname"], 300)
                offset = as_duration(change["offset_ms"])
                detail = f"{status} checkpoint for {alert}, group {change['group']} at {offset}."
                if diagnostic := change.get("after_diagnostic"):
                    detail += "\n" + log_excerpt(diagnostic.strip(), 2000)
                yield "Alert checkpoint failed", path, detail


def delay_failure(gate, end):
    limit = as_duration(gate["max_delay_ms"])
    group = next((row for row in gate["groups"] if row["status"] in ("delayed", "missing_after")), None)
    if group is None:
        detail = f"No baseline firing through {end} in any selected group to evaluate the maximum delay of {limit}."
        if gate["groups"]:
            first = gate["groups"][0]
            candidate = first["after_first_firing_offset_ms"]
            observation = f"candidate first fired at {as_duration(candidate)}" if candidate is not None else "no candidate firing"
            detail += f" In group {first['group']}, {observation}."
        return detail
    baseline = as_duration(group["before_first_firing_offset_ms"])
    detail = f"Maximum delay {limit}. In group {group['group']}, baseline first fired at {baseline}"
    if group["status"] == "missing_after":
        return f"{detail}, no candidate firing through {end}."
    candidate = as_duration(group["after_first_firing_offset_ms"])
    delay = as_duration(group["first_firing_delta_ms"])
    return f"{detail}, candidate at {candidate} ({delay} later)."


def deadline_failure(gate, end):
    group = next(row for row in gate["groups"] if row["status"] != "passed")
    detail = f"Fire by {as_duration(gate['fire_by_ms'])}. In group {group['group']}, "
    if group["status"] == "missing_after":
        return detail + f"no candidate firing through {end}."
    return detail + f"candidate first fired at {as_duration(group['after_first_firing_offset_ms'])}."


def quiet_failure(gate):
    group = next(row for row in gate["groups"] if row["status"] != "passed")
    limit = as_duration(gate["quiet_through_ms"])
    first = as_duration(group["after_first_firing_offset_ms"])
    ticks = group["after_firing_ticks"]
    return (f"Stay quiet through {limit}. In group {group['group']}, candidate first fired at {first} "
            f"({ticks} firing {'tick' if ticks == 1 else 'ticks'} in the quiet window).")


def resolution_failure(gate, end):
    group = next(row for row in gate["groups"] if row["status"] != "passed")
    limit = as_duration(gate["resolve_by_ms"])
    if group["status"] == "missing_after":
        candidate = f"no candidate firing observed through {end}"
    elif group["status"] == "still_firing":
        candidate = f"candidate still firing at the final evaluation ({as_duration(group['after_last_firing_offset_ms'])})"
    else:
        last = as_duration(group["after_last_firing_offset_ms"])
        candidate = f"candidate last fired at {last} and resolved at {as_duration(group['after_resolved_offset_ms'])}"
    if group["before_resolved_offset_ms"] is not None:
        baseline = f"Baseline resolved at {as_duration(group['before_resolved_offset_ms'])}"
    elif group["before_last_firing_offset_ms"] is not None:
        baseline = f"Baseline still firing at {as_duration(group['before_last_firing_offset_ms'])}"
    else:
        baseline = f"No baseline firing observed through {end}"
    return f"Resolve by {limit}. In group {group['group']}, {candidate}. {baseline}."


def refire_failure(gate, end):
    group = next(row for row in gate["groups"] if row["status"] != "passed")
    after = group["after_refires"]
    if after is None:
        candidate = f"no candidate firing observed through {end}"
    else:
        excess = as_duration(group["first_excess_refire_offset_ms"])
        candidate = f"candidate refired {after} {'time' if after == 1 else 'times'}, first exceeding the limit at {excess}"
    before = group["before_refires"]
    baseline = (f"No baseline firing observed through {end}" if before is None else
                f"Baseline refired {before} {'time' if before == 1 else 'times'}")
    return f"Maximum refires {gate['max_refires']}. In group {group['group']}, {candidate}. {baseline}."


def instance_failure(gate):
    group = next(row for row in gate["groups"] if row["status"] != "passed")
    first = as_duration(group["first_excess_offset_ms"])
    peak = as_duration(group["after_peak_offset_ms"])
    count = group["first_excess_count"]
    return (f"In group {group['group']}, {count} {'instance was' if count == 1 else 'instances were'} firing at {first}, "
            f"the first tick over the limit of {gate['max_firing_instances']}. "
            f"Candidate peak {group['after_peak']} at {peak}. Baseline peak {group['before_peak']}.")


def distinct_instance_failure(gate):
    group = next(row for row in gate["groups"] if row["status"] != "passed")
    first = as_duration(group["first_excess_offset_ms"])
    detail = (f"In group {group['group']}, the distinct instance count first exceeded the limit of "
              f"{gate['max_distinct_instances']} at {first} ({group['first_excess_count']} observed). "
              f"Candidate total {group['after_distinct']}. Baseline total {group['before_distinct']}.")
    if names := group["after_varying_labels"]:
        keys = [promql_label_name(log_excerpt(name, 40)) for name in names[:3]]
        if len(names) > len(keys):
            keys.append(f"{len(names) - len(keys)} more")
        detail += " Varying labels include " + ", ".join(keys) + "."
    return detail


def timing_findings(report):
    checks = (report["timeline"],) if "timeline" in report else report.get("timeline_policy", {}).get("checks", ())
    for check in checks:
        if timeline_passed(check):
            continue
        end = as_duration(check["end_offset_ms"])
        reasons = [f"Alert {log_excerpt(timeline_alert_label(check), 300)}."]
        if (delay := check.get("gate")) and not delay["passed"]:
            reasons.append(delay_failure(delay, end))
        if (deadline := check.get("deadline_gate")) and not deadline["passed"]:
            reasons.append(deadline_failure(deadline, end))
        if (quiet := check.get("quiet_gate")) and not quiet["passed"]:
            reasons.append(quiet_failure(quiet))
        if (resolution := check.get("resolution_gate")) and not resolution["passed"]:
            reasons.append(resolution_failure(resolution, end))
        if (refires := check.get("refire_gate")) and not refires["passed"]:
            reasons.append(refire_failure(refires, end))
        if (instances := check.get("instance_gate")) and not instances["passed"]:
            reasons.append(instance_failure(instances))
        if (distinct := check.get("distinct_instance_gate")) and not distinct["passed"]:
            reasons.append(distinct_instance_failure(distinct))
        bundle = check.get("bundle")
        path = bundle["path"] if bundle else check["fixture_path"]
        yield "Alert timing failed", path, " ".join(reasons)


def coverage_findings(report):
    for check in report.get("bundle_coverage", {}).get("checks", ()):
        if not coverage_passed(check["coverage"]):
            reasons = coverage_failures(check["coverage"])
            detail = " ".join(log_excerpt(reason, 1400) for reason in reasons)
            yield "Bundle coverage failed", check["path"], detail


def alert_coverage_findings(report):
    coverage = report.get("alert_coverage")
    if not coverage or coverage["passed"]:
        return
    bundles = (report["bundle"],) if "bundle" in report else report.get("bundles", ())
    archives = {fixture["path"]: bundle["path"] for fixture, bundle in zip(report["fixtures"], bundles)}
    for check in coverage["checks"]:
        if check["status"] == "covered":
            continue
        # Untested candidate names have no fixture to attach to.
        path = check["fixtures"][0] if check["fixtures"] else None
        detail = f"{alert_coverage_result(check)} for {log_excerpt(check['alertname'], 300)}."
        yield "Alert coverage failed", archives.get(path, path), detail


def emit_replay_annotations(report, repo: Path, workspace: Path):
    pinned = report.get("fixture_commit") is not None or (
        report.get("commits") is not None and ("bundle" in report or "bundles" in report)
    )
    prefix = checkout_prefix(repo, workspace) if pinned else None
    streams = (checkpoint_findings(report), timing_findings(report), coverage_findings(report),
               alert_coverage_findings(report))
    emitted = 0
    # Rotate across gates so a long list of checkpoint failures cannot hide a timing or coverage failure.
    for findings in zip_longest(*streams):
        for finding in findings:
            if finding is None:
                continue
            if emitted == ANNOTATION_LIMIT:
                print("Additional failures are listed in the comparison reports.", flush=True)
                return
            title, path, detail = finding
            if path is None:
                emit_error(title, detail)
            else:
                location = committed_location(prefix, path) if pinned else working_location(repo, workspace, path)
                emit_error(title, f"{log_excerpt(path, 800)}\n{detail}", location)
            emitted += 1
