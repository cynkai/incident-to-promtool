"""Replay a captured payment page and warning through two Alertmanager routing changes."""

import json
from pathlib import Path
import shutil
import sys

from . import run_demo_cli, sample_files
from .export_example import export_example


INPUTS = {
    "page.webhook.json": "alertmanager.webhook.json",
    "warning.webhook.json": "payment-warning.webhook.json",
    "baseline.yml": "payment-routing-audit.yml",
    "stop.yml": "payment-routing-stop.yml",
    "retire-audit.yml": "payment-routing.yml",
}
ONCALL = "payments-oncall"
AUDIT = "payments-audit"
TRIAGE = "payments-triage"


def run_routing_demo(workspace, amtool, destination):
    executable = shutil.which(amtool)
    if not executable:
        raise ValueError(f"amtool executable not found: {amtool}. Install the Alertmanager tools or pass --amtool PATH.")
    amtool = str(Path(executable).absolute())
    samples = sample_files()
    for name, sample in INPUTS.items():
        (workspace / name).write_bytes(samples.joinpath(sample).read_bytes())

    lines = [
        "## Payment on-call routing replay", "",
        "Replay the payment page and warning with `payments-oncall` protected.", "",
        "| Proposed change | Page receivers before | Page receivers after | Alerts checked | Alerts losing on-call | Gate |",
        "| --- | --- | --- | ---: | ---: | --- |",
    ]
    outputs = []
    for change, candidate, stem, retained in (
        ("Stop after the audit copy", "stop.yml", "oncall-lost", AUDIT),
        ("Retire the audit copy", "retire-audit.yml", "audit-retired", ONCALL),
    ):
        machine, junit = f"{stem}.json", f"{stem}.junit.xml"
        with (workspace / machine).open("wb") as output:
            result = run_demo_cli(workspace, [
                "compare-routing", "page.webhook.json", "warning.webhook.json",
                "--before", "baseline.yml", "--after", candidate,
                "--fail-on", "protected-removal", "--protect-receiver", ONCALL,
                "--format", "json", "--junit-report", junit, "--amtool", amtool,
            ], stdout=output)
        if result.returncode == 2:
            return 2  # compare-routing already printed the input or amtool diagnostic.
        expected_loss = int(retained != ONCALL)
        if result.returncode != expected_loss:
            raise ValueError(f"unexpected routing verdict for {candidate}: expected exit {expected_loss}, got {result.returncode}")
        report = json.loads((workspace / machine).read_bytes())
        page_capture, warning_capture = report["webhooks"]
        page, = page_capture["alerts"]
        warning, = warning_capture["alerts"]
        summary = report["summary"]
        if (page["before_receivers"] != [AUDIT, ONCALL] or page["after_receivers"] != [retained]
                or warning["before_receivers"] != [TRIAGE] or warning["after_receivers"] != [TRIAGE]
                or summary != {"alerts": 2, "changed": 1, "removed_from": 1, "protected_losses": expected_loss}
                or report["passed"] != (retained == ONCALL) or not (workspace / junit).stat().st_size):
            raise ValueError(f"{candidate} did not produce the expected payment routing evidence")
        before = ", ".join(f"`{name}`" for name in page["before_receivers"])
        after = ", ".join(f"`{name}`" for name in page["after_receivers"])
        verdict = "Pass" if report["passed"] else "Fail"
        lines.append(f"| {change} | {before} | {after} | {summary['alerts']} | {summary['protected_losses']} | {verdict} |")
        outputs.extend((machine, junit))
    lines.extend(["", f"The warning kept `{TRIAGE}` in both comparisons."])
    markdown = ("\n".join(lines) + "\n").encode("utf-8")
    if destination is not None:
        (workspace / "review.md").write_bytes(markdown)
        export_example(workspace, destination, (*INPUTS, *outputs, "review.md"))
        print(f"Saved captures, configurations and routing reports in {destination}.", file=sys.stderr)
    sys.stdout.buffer.write(markdown)
    return 0
