"""Compare retention durations against a brief queue dip and a sustained drain."""

import json
import shutil
import sys

from . import capture_demo_fixture, run_demo_cli, sample_files
from .export_example import export_example


SAMPLES = ("flapping.incident.json", "flapping.matrix.json", "incident.json", "incident.matrix.json",
           "baseline.rules.yml", "sweep.policy.json")
FIXTURES = ("queue.test.yml", "capture.json", "recovery.test.yml", "recovery.capture.json")
REPORTS = ("review.md", "review.json", "review.xml")


def run_sweep_demo(workspace, promtool, destination, durations):
    samples = sample_files().joinpath("recovery")
    for name in SAMPLES:
        (workspace / name).write_bytes(samples.joinpath(name).read_bytes())
    capture_demo_fixture(workspace, "flapping.incident.json", "queue.test.yml", matrix="flapping.matrix.json")
    capture_demo_fixture(workspace, "incident.json", "recovery.test.yml", summary="recovery.capture.json")

    values = durations or ("0s", "1m", "2m", "4m")
    with (workspace / "review.md").open("wb") as markdown:
        comparison = run_demo_cli(workspace, [
            "compare-candidates", "queue.test.yml", "recovery.test.yml", "--before", "baseline.rules.yml",
            "--capture-summary", "capture.json", "--capture-summary", "recovery.capture.json",
            "--timeline-policy", "sweep.policy.json", "--vary-alert", "PaymentQueueBacklog",
            *(f"--keep-firing-for={value}" for value in values),
            "--promtool", promtool, "--json-report", "review.json", "--junit-report", "review.xml",
        ], stdout=markdown)
    if comparison.returncode == 2:
        return 2  # The comparison already printed its input or engine diagnostic.
    if comparison.returncode not in (0, 1):
        raise ValueError(f"the retention comparison stopped with exit code {comparison.returncode}")
    if any((workspace / name).stat().st_size == 0 for name in REPORTS):
        raise ValueError("the retention sweep produced an incomplete report")

    descriptions = {
        "queue.test.yml": "queue depth briefly dips below the threshold before the final drain",
        "recovery.test.yml": "queue depth falls below the threshold at 3m and stays there",
    }
    policy = json.loads((workspace / "sweep.policy.json").read_bytes())
    context = ["## Two payment queue incidents", ""]
    for check in policy["checks"]:
        source = check["source"]
        context.append(f"- In `{source}`, {descriptions[source]}. The alert must fire by {check['fire_by']} "
                       f"and clear by {check['resolve_by']}, with at most {check['max_refires']} refires.")
    if destination is not None:
        export_example(workspace, destination, (*SAMPLES, *FIXTURES, *REPORTS))
        print(f"Saved the two incidents, policy and reports in {destination}.", file=sys.stderr)
    print("\n".join(context) + "\n", flush=True)
    with (workspace / "review.md").open("rb") as markdown:
        shutil.copyfileobj(markdown, sys.stdout.buffer)
    return 0
