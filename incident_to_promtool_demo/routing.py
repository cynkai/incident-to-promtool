"""Replay changes to the receivers and notification integrations for payment alerts."""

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
    "with-webhook.yml": "payment-routing-webhook.yml",
}
ONCALL = "payments-oncall"
AUDIT = "payments-audit"
TRIAGE = "payments-triage"


def replay_change(workspace, amtool, stem, before, after, gate_options, expected_exit):
    machine, junit = f"{stem}.json", f"{stem}.junit.xml"
    with (workspace / machine).open("wb") as output:
        result = run_demo_cli(workspace, [
            "compare-routing", "page.webhook.json", "warning.webhook.json",
            "--before", before, "--after", after, *gate_options,
            "--format", "json", "--junit-report", junit, "--amtool", amtool,
        ], stdout=output)
    if result.returncode == 2:
        raise ValueError(f"could not complete routing comparison for {stem}")
    if result.returncode != expected_exit:
        raise ValueError(f"unexpected routing verdict for {stem}: expected exit {expected_exit}, got {result.returncode}")
    if not (workspace / junit).stat().st_size:
        raise ValueError(f"empty routing test report for {stem}")
    return json.loads((workspace / machine).read_bytes()), (machine, junit)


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
        expected_loss = int(retained != ONCALL)
        report, files = replay_change(workspace, amtool, stem, "baseline.yml", candidate,
                                      ["--fail-on", "protected-removal", "--protect-receiver", ONCALL], expected_loss)
        page_capture, warning_capture = report["webhooks"]
        page, = page_capture["alerts"]
        warning, = warning_capture["alerts"]
        summary = report["summary"]
        if (page["before_receivers"] != [AUDIT, ONCALL] or page["after_receivers"] != [retained]
                or warning["before_receivers"] != [TRIAGE] or warning["after_receivers"] != [TRIAGE]
                or summary != {"alerts": 2, "changed": 1, "removed_from": 1, "protected_losses": expected_loss}
                or report["passed"] != (retained == ONCALL)):
            raise ValueError(f"{candidate} did not produce the expected payment routing evidence")
        before = ", ".join(f"`{name}`" for name in page["before_receivers"])
        after = ", ".join(f"`{name}`" for name in page["after_receivers"])
        verdict = "Pass" if report["passed"] else "Fail"
        lines.append(f"| {change} | {before} | {after} | {summary['alerts']} | {summary['protected_losses']} | {verdict} |")
        outputs.extend(files)
    lines.extend(["", f"The warning kept `{TRIAGE}` in both comparisons."])

    report, files = replay_change(workspace, amtool, "webhook-lost", "with-webhook.yml", "retire-audit.yml",
                                  ["--fail-on", "integration-removal"], 1)
    page, warning = (capture["alerts"][0] for capture in report["webhooks"])
    reduction = {"receiver": ONCALL, "integration": "webhook_configs", "before": 1, "after": 0}
    if (page["before_receivers"] != [ONCALL] or page["after_receivers"] != [ONCALL]
            or page["integration_reductions"] != [reduction] or page["passed"] or not warning["passed"]
            or report["summary"]["integration_failures"] != 1 or report["summary"]["changed"] != 0):
        raise ValueError("the webhook removal did not reproduce the expected payment routing evidence")
    outputs.extend(files)
    lines.extend(["", "### Remove the on-call notification webhook", "",
                  f"The page still selects `{ONCALL}`, but its `webhook_configs` count falls from 1 to 0. "
                  "The integration-removal check fails for the page and passes for the warning."])
    markdown = ("\n".join(lines) + "\n").encode("utf-8")
    if destination is not None:
        (workspace / "review.md").write_bytes(markdown)
        export_example(workspace, destination, (*INPUTS, *outputs, "review.md"))
        print(f"Saved captures, configurations and routing reports in {destination}.", file=sys.stderr)
    sys.stdout.buffer.write(markdown)
    return 0
