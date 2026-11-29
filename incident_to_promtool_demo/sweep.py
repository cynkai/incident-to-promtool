"""Explore alert firing delays and retention on recorded payment queue traces."""

import json
import shutil
import sys

from . import capture_demo_fixture, run_demo_cli, sample_files
from .export_example import export_example


QUEUE_TRACES = (
    ("flapping.incident.json", "flapping.matrix.json", "queue.test.yml", "capture.json"),
    ("incident.json", "incident.matrix.json", "recovery.test.yml", "recovery.capture.json"),
)
SPIKE_TRACE = ("spike.incident.json", "spike.matrix.json", "spike.test.yml", "spike.capture.json")
REPORTS = ("review.md", "review.json", "review.xml")


def run_sweep_demo(workspace, promtool, destination, firing_durations, retention_durations):
    traces = (*QUEUE_TRACES, SPIKE_TRACE) if firing_durations else QUEUE_TRACES
    samples = sample_files().joinpath("recovery")
    sources = ["baseline.rules.yml", "sweep.policy.json"]
    for config, matrix, _, _ in traces:
        sources.extend((config, matrix))
    for name in sources:
        (workspace / name).write_bytes(samples.joinpath(name).read_bytes())

    fixtures = []
    summaries = []
    for config, matrix, fixture, summary in traces:
        capture_demo_fixture(workspace, config, fixture, matrix=matrix, summary=summary)
        fixtures.append(fixture)
        summaries.append(summary)
    if not firing_durations and not retention_durations:
        retention_durations = ("0s", "1m", "2m", "4m")
    with (workspace / "review.md").open("wb") as markdown:
        comparison = run_demo_cli(workspace, [
            "compare-candidates", *fixtures, "--before", "baseline.rules.yml",
            *(f"--capture-summary={summary}" for summary in summaries),
            "--timeline-policy", "sweep.policy.json", "--vary-alert", "PaymentQueueBacklog",
            *(f"--for={value}" for value in firing_durations or ()),
            *(f"--keep-firing-for={value}" for value in retention_durations or ()),
            "--promtool", promtool, "--json-report", "review.json", "--junit-report", "review.xml",
        ], stdout=markdown)
    if comparison.returncode == 2:
        return 2  # The comparison already printed its input or engine diagnostic.
    if comparison.returncode not in (0, 1):
        raise ValueError(f"the comparison stopped with exit code {comparison.returncode}")
    if any((workspace / name).stat().st_size == 0 for name in REPORTS):
        raise ValueError("the sweep produced an incomplete report")

    descriptions = {
        "queue.test.yml": "queue depth briefly dips below the threshold before the final drain",
        "recovery.test.yml": "queue depth falls below the threshold at 3m and stays there",
    }
    policy = json.loads((workspace / "sweep.policy.json").read_bytes())
    count = "three" if firing_durations else "two"
    context = [f"## {count.capitalize()} payment queue incidents", ""]
    for check in policy["checks"]:
        source = check["source"]
        context.append(f"- In `{source}`, {descriptions[source]}. The alert must fire by {check['fire_by']} "
                       f"and clear by {check['resolve_by']}, with at most {check['max_refires']} refires.")
    if firing_durations:
        context.append("- In `spike.test.yml`, queue depth crosses the threshold for one evaluation at 1m. "
                       "The alert must stay quiet at 1m, 2m and 3m.")
    if destination is not None:
        export_example(workspace, destination, (*sources, *fixtures, *summaries, *REPORTS))
        print(f"Saved the {count} incidents, policy and reports in {destination}.", file=sys.stderr)
    print("\n".join(context) + "\n", flush=True)
    with (workspace / "review.md").open("rb") as markdown:
        shutil.copyfileobj(markdown, sys.stdout.buffer)
    return 0
