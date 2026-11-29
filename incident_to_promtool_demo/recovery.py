"""Replay the payment queue incident and report whether each rule clears on time."""

import json
import sys

from incident_to_promtool import as_duration

from . import capture_demo_fixture, run_demo_cli, sample_files
from .export_example import export_example


SAMPLES = ("incident.json", "incident.matrix.json", "baseline.rules.yml", "keep-firing.rules.yml")
OUTPUTS = (*SAMPLES, "queue.test.yml", "capture.json", "review.md", "review.json", "review.xml")


def recovery_summary(report):
    rows = []
    expected = [("immediate", "passed", 180_000), ("held", "late", 300_000)]
    for candidate, (name, status, resolved_at) in zip(report["candidates"], expected, strict=True):
        comparison = candidate["comparison"]
        checkpoints = comparison["summary"]["after"]
        deadline = comparison["timeline"]["deadline_gate"]
        firing, = deadline["groups"]
        resolution = comparison["timeline"]["resolution_gate"]
        recovery, = resolution["groups"]
        fired = firing["after_first_firing_offset_ms"]
        cleared = recovery["after_resolved_offset_ms"]
        if (candidate["name"] != name or checkpoints != {"matched": 3, "total": 3}
                or not comparison["gate"]["passed"] or not deadline["passed"] or fired != 120_000
                or recovery["status"] != status or cleared != resolved_at
                or candidate["passed"] != (status == "passed")):
            sys.exit(f"Unexpected result for {candidate['name']}: {checkpoints['matched']}/{checkpoints['total']} "
                     f"checkpoints, first firing offset (ms) {fired}, recovery offset (ms) {cleared}, "
                     f"recovery status {recovery['status']}.")
        rows.append(f"| {name} | {checkpoints['matched']}/{checkpoints['total']} | {as_duration(fired)} "
                    f"| {as_duration(cleared)} | {recovery['status'].title()} |")
    return "\n".join([
        "## Payment queue recovery demo", "",
        f"Deadlines from replay start are {as_duration(deadline['fire_by_ms'])} to fire "
        f"and {as_duration(resolution['resolve_by_ms'])} to clear.", "",
        "| Candidate | Checkpoints | First firing | Cleared | Recovery deadline |",
        "| --- | ---: | ---: | ---: | --- |", *rows,
    ])


def run_recovery_demo(workspace, promtool, destination):
    samples = sample_files().joinpath("recovery")
    for name in SAMPLES:
        (workspace / name).write_bytes(samples.joinpath(name).read_bytes())
    capture_demo_fixture(workspace, "incident.json", "queue.test.yml")
    with (workspace / "review.md").open("wb") as markdown:
        compared = run_demo_cli(workspace, [
            "compare-candidates", "queue.test.yml", "--capture-summary", "capture.json",
            "--before", "baseline.rules.yml", "--candidate", "immediate", "baseline.rules.yml",
            "--candidate", "held", "keep-firing.rules.yml", "--timeline-alertname", "PaymentQueueBacklog",
            "--timeline-end", "6m", "--timeline-fire-by", "2m", "--timeline-resolve-by", "4m",
            "--promtool", promtool, "--json-report", "review.json", "--junit-report", "review.xml",
        ], stdout=markdown)
    if compared.returncode != 1:
        compared.check_returncode()
        sys.exit("Expected the held alert to miss the recovery deadline.")
    summary = recovery_summary(json.loads((workspace / "review.json").read_bytes()))
    if destination is not None:
        export_example(workspace, destination, OUTPUTS)
        print(f"Saved replay inputs and reports to {destination}.", file=sys.stderr)
    print(summary)
    return 0
