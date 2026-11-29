"""Test the queue alert settings that passed two incidents against a held-out spike."""

import json
import sys

from incident_to_promtool import as_duration

from . import run_demo_cli
from .export_example import export_example
from .sweep import QUEUE_TRACES, SPIKE_TRACE, prepare_queue_traces


def stage_files(stage):
    return f"{stage}.md", f"{stage}.json", f"{stage}.xml", f"{stage}-passing.zip"


def compare_stage(workspace, stage, arguments, promtool):
    markdown, machine, junit, archive = stage_files(stage)
    with (workspace / markdown).open("wb") as output:
        result = run_demo_cli(workspace, [
            "compare-candidates", *arguments, "--before", "baseline.rules.yml", "--promtool", promtool,
            "--json-report", machine, "--junit-report", junit, "--export-passing", archive, "--include-evidence",
        ], stdout=output)
    if result.returncode == 2:
        return None  # The comparison already printed its input or engine diagnostic.
    if result.returncode not in (0, 1) or not all((workspace / name).stat().st_size for name in stage_files(stage)):
        raise ValueError(f"the {stage} comparison did not produce a complete review")
    return json.loads((workspace / machine).read_bytes())


def holdout_summary(training, holdout):
    trained = sum(row["passed"] for row in training["candidates"])
    passed = sum(row["passed"] for row in holdout["candidates"])
    lines = [
        "## Payment queue holdout replay", "",
        f"**{len(training['candidates'])} settings tested → {trained} passed both training incidents "
        f"→ {passed} passed the held-out spike.**", "",
        "The training incidents cover a brief dip and a sustained drain. The rules that passed the firing, recovery "
        "and refiring limits were replayed against a separate queue spike.", "",
        "The held-out queue crossed the threshold for one evaluation at 1m. The alert was expected to stay quiet "
        "at 1m, 2m and 3m.", "",
        "| Archived setting | Holdout checkpoints | Observed result |",
        "| --- | ---: | --- |",
    ]
    for row in holdout["candidates"]:
        comparison = row["comparison"]
        checkpoints = comparison["summary"]["after"]
        offsets = sorted({change["offset_ms"] for fixture in comparison["fixtures"] for change in fixture["changes"]
                          if change["after_diagnostic"] is not None})
        times = ", ".join(f"{offset // 60_000}m" if offset % 60_000 == 0 else as_duration(offset) for offset in offsets)
        observation = f"Unexpected firing at {times}." if times else "Stayed quiet at every checkpoint."
        lines.append(f"| `{row['name']}` | {checkpoints['matched']}/{checkpoints['total']} | {observation} |")
    return "\n".join(lines)


def run_holdout_demo(workspace, promtool, destination):
    sources, fixtures, summaries = prepare_queue_traces(workspace, (*QUEUE_TRACES, SPIKE_TRACE))
    durations = ("0s", "1m", "2m")
    training = compare_stage(workspace, "training", [
        *fixtures[:-1], *(f"--capture-summary={summary}" for summary in summaries[:-1]),
        "--timeline-policy", "sweep.policy.json", "--vary-alert", "PaymentQueueBacklog",
        *(f"--for={duration}" for duration in durations),
        *(f"--keep-firing-for={duration}" for duration in durations),
    ], promtool)
    if training is None:
        return 2
    holdout = compare_stage(workspace, "holdout", [
        fixtures[-1], "--capture-summary", summaries[-1], "--from-passing", "training-passing.zip", "--include-baseline",
    ], promtool)
    if holdout is None:
        return 2
    summary = holdout_summary(training, holdout)
    if destination is not None:
        explain = ("--explain", "--also-passed", "training-passing.zip")
        winner_files = {
            "winner-review.md": (*explain, "--format", "markdown"),
            "winner-review.json": (*explain, "--format", "json"),
            "winner.patch": ("--diff",),
        }
        for filename, arguments in winner_files.items():
            report = workspace / filename
            with report.open("wb") as output:
                result = run_demo_cli(workspace, ["export-candidate", "holdout-passing.zip", *arguments], stdout=output)
            if result.returncode != 0:
                return 2  # export-candidate already printed its diagnostic.
            if filename != "winner.patch" and not report.stat().st_size:
                raise ValueError(f"the combined winner review produced an empty {filename}")
        export_example(workspace, destination, (
            *sources, *fixtures, *summaries, *stage_files("training"), *stage_files("holdout"), *winner_files,
        ))
        print(f"Saved the three incidents and both stages' reports and passing rules in {destination}.", file=sys.stderr)
        summary += ("\n\n`winner-review.md` and `winner-review.json` identify the winning rule by SHA-256 "
                    "and show which checks it passed in each stage. `winner.patch` shows the changes from the tested "
                    "holdout baseline to the winning rule.")
    else:
        summary += "\n\nUse `--output-dir NEW` to keep the incident inputs, reports and both passing-rule archives."
    print(summary)
    return 0
