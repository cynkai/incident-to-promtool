"""Replay queue incidents and show the effects of retaining a firing alert."""

import json
import sys

from incident_to_promtool import as_duration

from . import capture_demo_fixture, run_demo_cli, sample_files
from .export_example import export_example


REPORTS = ("review.md", "review.json", "review.xml")


def queue_summary(report, flapping):
    rows = []
    expected_resolution = [("immediate", 180_000), ("held", 300_000)]
    if flapping:
        expected_resolution = [("immediate", 420_000), ("bridge", 540_000), ("long-hold", 660_000)]
    for candidate, (name, resolved_at) in zip(report["candidates"], expected_resolution, strict=True):
        comparison = candidate["comparison"]
        checkpoints = comparison["summary"]["after"]
        deadline = comparison["timeline"]["deadline_gate"]
        firing, = deadline["groups"]
        resolution = comparison["timeline"]["resolution_gate"]
        recovery, = resolution["groups"]
        fired = firing["after_first_firing_offset_ms"]
        cleared = recovery["after_resolved_offset_ms"]
        resolve_by = 540_000 if flapping else 240_000
        on_time = resolved_at <= resolve_by
        expected_status = "passed" if on_time else "late"
        expected_pass = on_time
        if (candidate["name"] != name or checkpoints != {"matched": 3, "total": 3}
                or not comparison["gate"]["passed"] or not deadline["passed"] or deadline["fire_by_ms"] != 120_000
                or fired != 120_000 or resolution["resolve_by_ms"] != resolve_by
                or resolution["passed"] != on_time or recovery["status"] != expected_status or cleared != resolved_at):
            sys.exit(f"Unexpected result for {candidate['name']}: {checkpoints['matched']}/{checkpoints['total']} "
                     f"checkpoints, first firing offset (ms) {fired}, recovery offset (ms) {cleared}, "
                     f"recovery status {recovery['status']}.")
        cells = [name, f"{checkpoints['matched']}/{checkpoints['total']}", as_duration(fired)]
        if flapping:
            refires = comparison["timeline"]["refire_gate"]
            group, = refires["groups"]
            count, excess = group["after_refires"], group["first_excess_refire_offset_ms"]
            expected_refires = (1, 300_000) if name == "immediate" else (0, None)
            expected_status = "too_many_refires" if name == "immediate" else "passed"
            if ((count, excess) != expected_refires or refires["max_refires"] != 0
                    or group["status"] != expected_status or refires["passed"] != (count == 0)):
                sys.exit(f"Unexpected refires for {name}: count {count}, first excess offset (ms) {excess}.")
            expected_pass = on_time and count == 0
            cells.extend([str(count), as_duration(excess) if excess is not None else "—"])
            verdict = "Passed" if candidate["passed"] else "Failed"
        else:
            verdict = recovery["status"].title()
        if candidate["passed"] != expected_pass:
            sys.exit(f"Unexpected overall verdict for {name}: passed={candidate['passed']}.")
        rows.append("| " + " | ".join([*cells, as_duration(cleared), verdict]) + " |")
    if flapping:
        return "\n".join([
            "## Payment queue flapping demo", "",
            "The queue dips below the threshold at 3m and stays below it from 7m. "
            "`keep_firing_for` defaults to 0m for `immediate` and is set to 2m for `bridge` and 4m for `long-hold`.", "",
            f"The alert must fire by {as_duration(deadline['fire_by_ms'])}, clear by "
            f"{as_duration(resolution['resolve_by_ms'])} and never refire.", "",
            "| Candidate | Checkpoints | First firing | Refires | First excess refire | Cleared | Overall |",
            "| --- | ---: | ---: | ---: | ---: | ---: | --- |", *rows,
        ])
    return "\n".join([
        "## Payment queue recovery demo", "",
        f"Deadlines from replay start are {as_duration(deadline['fire_by_ms'])} to fire "
        f"and {as_duration(resolution['resolve_by_ms'])} to clear.", "",
        "| Candidate | Checkpoints | First firing | Cleared | Recovery deadline |",
        "| --- | ---: | ---: | ---: | --- |", *rows,
    ])


def run_queue_demo(workspace, promtool, destination, *, flapping):
    samples = sample_files().joinpath("recovery")
    config, matrix = "incident.json", "incident.matrix.json"
    candidates = [("immediate", "baseline.rules.yml"), ("held", "keep-firing.rules.yml")]
    limits = ["--timeline-end", "6m", "--timeline-resolve-by", "4m"]
    if flapping:
        config, matrix = "flapping.incident.json", "flapping.matrix.json"
        candidates = [("immediate", "baseline.rules.yml"), ("bridge", "keep-firing.rules.yml"),
                      ("long-hold", "long-hold.rules.yml")]
        limits = ["--timeline-end", "12m", "--timeline-resolve-by", "9m", "--timeline-max-refires", "0"]
    (workspace / "incident.json").write_bytes(samples.joinpath(config).read_bytes())
    (workspace / "incident.matrix.json").write_bytes(samples.joinpath(matrix).read_bytes())
    rules = []
    candidate_options = []
    for name, rule in candidates:
        (workspace / rule).write_bytes(samples.joinpath(rule).read_bytes())
        rules.append(rule)
        candidate_options.extend(["--candidate", name, rule])
    capture_demo_fixture(workspace, "incident.json", "queue.test.yml")
    with (workspace / "review.md").open("wb") as markdown:
        compared = run_demo_cli(workspace, [
            "compare-candidates", "queue.test.yml", "--capture-summary", "capture.json",
            "--before", "baseline.rules.yml", *candidate_options, "--timeline-alertname", "PaymentQueueBacklog",
            "--timeline-fire-by", "2m", *limits,
            "--promtool", promtool, "--json-report", "review.json", "--junit-report", "review.xml",
        ], stdout=markdown)
    if compared.returncode != 1:
        compared.check_returncode()
        sys.exit("Expected a candidate to fail the payment queue comparison.")
    summary = queue_summary(json.loads((workspace / "review.json").read_bytes()), flapping)
    if destination is not None:
        export_example(workspace, destination, ("incident.json", "incident.matrix.json", *rules,
                                                "queue.test.yml", "capture.json", *REPORTS))
        print(f"Saved replay inputs and reports to {destination}.", file=sys.stderr)
    print(summary)
    return 0
