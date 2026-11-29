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
PASSING_RULES = "passing-rules.zip"


def prepare_queue_traces(workspace, traces):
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
    return sources, fixtures, summaries


def run_sweep_demo(workspace, promtool, destination, firing_durations, retention_durations, *,
                   save_passing=False, include_evidence=False):
    traces = (*QUEUE_TRACES, SPIKE_TRACE) if firing_durations else QUEUE_TRACES
    sources, fixtures, summaries = prepare_queue_traces(workspace, traces)
    if not firing_durations and not retention_durations:
        retention_durations = ("0s", "1m", "2m", "4m")
    outputs = list(REPORTS)
    export_options = []
    if save_passing:
        outputs.append(PASSING_RULES)
        export_options.extend(("--export-passing", PASSING_RULES))
    if include_evidence:
        export_options.append("--include-evidence")
    with (workspace / "review.md").open("wb") as markdown:
        comparison = run_demo_cli(workspace, [
            "compare-candidates", *fixtures, "--before", "baseline.rules.yml",
            *(f"--capture-summary={summary}" for summary in summaries),
            "--timeline-policy", "sweep.policy.json", "--vary-alert", "PaymentQueueBacklog",
            *(f"--for={value}" for value in firing_durations or ()),
            *(f"--keep-firing-for={value}" for value in retention_durations or ()),
            "--promtool", promtool, "--json-report", "review.json", "--junit-report", "review.xml", *export_options,
        ], stdout=markdown)
    if comparison.returncode == 2:
        return 2  # The comparison already printed its input or engine diagnostic.
    if comparison.returncode not in (0, 1):
        raise ValueError(f"the comparison stopped with exit code {comparison.returncode}")
    if any((workspace / name).stat().st_size == 0 for name in outputs):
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
        export_example(workspace, destination, (*sources, *fixtures, *summaries, *outputs))
        print(f"Saved the {count} incidents, policy and reports in {destination}.", file=sys.stderr)
        if save_passing:
            print("From the saved directory, list the passing candidates with\n"
                  f"  incident-to-promtool export-candidate {PASSING_RULES} --list\n"
                  "If one candidate passed, extract it with\n"
                  f"  incident-to-promtool export-candidate {PASSING_RULES} --output-dir selected-rules\n"
                  "If several passed, add --candidate 'exact name from the list'.", file=sys.stderr)
        if include_evidence:
            print("Inspect the saved checkpoint and timing results offline with\n"
                  f"  incident-to-promtool export-candidate {PASSING_RULES} --explain", file=sys.stderr)
    print("\n".join(context) + "\n", flush=True)
    with (workspace / "review.md").open("rb") as markdown:
        shutil.copyfileobj(markdown, sys.stdout.buffer)
    return 0
