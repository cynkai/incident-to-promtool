"""Replay changes to the receivers and notification integrations for payment alerts."""

import json
from pathlib import Path
import shutil
import subprocess
import sys

from alertmanager_routing import ROUTING_GATE_COUNTS

from . import run_demo_cli, sample_files
from .export_example import export_example


INPUTS = {
    "page.webhook.json": "alertmanager.webhook.json",
    "warning.webhook.json": "payment-warning.webhook.json",
    "alerts.api.json": "payment-routing-alerts.api.json",
    "grafana.webhook.json": "payment-grafana.webhook.json",
    "oncall-delivery.webhook.json": "payment-oncall-delivery.webhook.json",
    "baseline.yml": "payment-routing-audit.yml",
    "stop.yml": "payment-routing-stop.yml",
    "retire-audit.yml": "payment-routing.yml",
    "with-webhook.yml": "payment-routing-webhook.yml",
    "replaced-webhook.yml": "payment-routing-webhook-replaced.yml",
    "firing-only.yml": "payment-routing-webhook-firing-only.yml",
    "overlap.yml": "payment-routing-overlap.yml",
}
ONCALL = "payments-oncall"
AUDIT = "payments-audit"
TRIAGE = "payments-triage"


def replay_change(workspace, amtool, stem, before, after, gate_options, expected_exit,
                  *, captures=("page.webhook.json", "warning.webhook.json")):
    machine, junit = f"{stem}.json", f"{stem}.junit.xml"
    with (workspace / machine).open("wb") as output:
        result = run_demo_cli(workspace, [
            "compare-routing", *captures,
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


def replay_api_snapshot(workspace, amtool):
    fixture = "api-capture.json"
    prepared = run_demo_cli(workspace, [
        "prepare-routing-capture", "alerts.api.json", "--input-format", "alertmanager-api",
        "--verify-api-receivers", "retire-audit.yml", "--keep-label", "alertname", "--keep-label", "severity",
        "--amtool", amtool, "--output", fixture,
    ], stdout=None)
    if prepared.returncode:
        raise ValueError("could not prepare a routing fixture matching the API snapshot's receivers")
    report, files = replay_change(workspace, amtool, "api-replay", "retire-audit.yml", "stop.yml",
                                  ["--fail-on", "protected-removal", "--protect-receiver", ONCALL], 1,
                                  captures=(fixture,))
    page, warning = report["webhooks"][0]["alerts"]
    if (page["removed_protected_receivers"] != [ONCALL] or page["after_receivers"] != [AUDIT]
            or not warning["passed"] or warning["after_receivers"] != [TRIAGE]
            or report["summary"]["protected_losses"] != 1):
        raise ValueError("the prepared API snapshot did not reproduce the lost on-call page")
    return (fixture, *files)


def replay_grafana_webhook(workspace, amtool):
    webhook, fixture = "grafana.webhook.json", "grafana-capture.json"
    prepared = run_demo_cli(workspace, [
        "prepare-routing-capture", webhook, "--input-format", "grafana-webhook", "--minimize-labels",
        "--verify-config", "retire-audit.yml", "--verify-config", "overlap.yml",
        "--amtool", amtool, "--output", fixture,
    ], stdout=None)
    if prepared.returncode:
        raise ValueError("could not prepare the Grafana webhook for routing replay")
    original = json.loads((workspace / webhook).read_bytes())["alerts"]
    capture = json.loads((workspace / fixture).read_bytes())["alerts"]
    original_keys = {name for alert in original for name in alert["labels"]}
    kept_keys = {name for alert in capture for name in alert["labels"]}
    dropped = original_keys - kept_keys
    report, files = replay_change(workspace, amtool, "grafana-replay", "retire-audit.yml", "overlap.yml",
                                  ["--fail-on", "duplicate-match-increase"], 1, captures=(fixture,))
    page, warning = report["webhooks"][0]["alerts"]
    if (page["duplicate_match_increases"] != [{"receiver": ONCALL, "before": 1, "after": 2}]
            or not warning["passed"] or warning["before_match_counts"] != {TRIAGE: 1}
            or warning["after_match_counts"] != {TRIAGE: 1}):
        raise ValueError("the prepared Grafana webhook did not reproduce the duplicate on-call route")
    kept_names = ", ".join(f"`{key}`" for key in sorted(kept_keys))
    dropped_names = ", ".join(f"`{key}`" for key in sorted(dropped))
    evidence = (f"`{fixture}` retains {kept_names} from `{webhook}` and drops {dropped_names}. "
                f"The payment page matches `{ONCALL}` once under `retire-audit.yml` and twice under `overlap.yml`. "
                f"The warning still matches `{TRIAGE}` once. See `grafana-replay.json` for both alerts.")
    return (fixture, *files), evidence


def replay_webhook_settings(workspace, amtool):
    outputs = []
    for stem, candidate, passing_gate, failing_gate, field, remaining in (
        ("webhook-replaced", "replaced-webhook.yml", "integration-removal", "webhook-target-removal",
         "webhook_target_losses", 1),
        ("resolved-webhook-lost", "firing-only.yml", "webhook-target-removal", "resolved-webhook-loss",
         "resolved_webhook_losses", 0),
    ):
        report, files = replay_change(workspace, amtool, stem, "with-webhook.yml", candidate,
                                      ["--fail-on", passing_gate, "--fail-on", failing_gate], 1)
        page, warning = (capture["alerts"][0] for capture in report["webhooks"])
        summary = report["summary"]
        loss = {"receiver": ONCALL, "before": 1, "after": remaining, "removed": 1}
        if (page["failed_gates"] != [failing_gate] or page[field] != [loss] or not warning["passed"]
                or summary[ROUTING_GATE_COUNTS[failing_gate]] != 1 or summary[ROUTING_GATE_COUNTS[passing_gate]]
                or summary["failed_alerts"] != 1 or summary["changed"]):
            raise ValueError(f"{candidate} did not produce the expected on-call webhook evidence")
        outputs.extend(files)
    return outputs


def replay_delivery_webhook(workspace, amtool):
    fixture = "delivery-capture.json"
    prepare = ["prepare-routing-capture", "oncall-delivery.webhook.json",
               "--keep-label", "alertname", "--keep-label", "severity", "--amtool", amtool]
    prepared = run_demo_cli(workspace, [*prepare, "--verify-webhook-receiver", "baseline.yml",
                                        "--verify-config", "stop.yml", "--output", fixture], stdout=None)
    if prepared.returncode:
        raise ValueError("could not prepare the two alerts sent to the payment on-call receiver")
    rejected = "unverified-capture.json"
    wrong = run_demo_cli(workspace, [*prepare, "--verify-webhook-receiver", "stop.yml", "--output", rejected],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if wrong.returncode != 1 or wrong.stdout or (workspace / rejected).exists():
        raise ValueError("expected the audit-only configuration to fail the webhook receiver check. "
                         + wrong.stderr.decode(errors="replace").strip())
    report, files = replay_change(workspace, amtool, "delivery-replay", "baseline.yml", "stop.yml",
                                  ["--fail-on", "protected-removal", "--protect-receiver", ONCALL], 1,
                                  captures=(fixture,))
    alerts = report["webhooks"][0]["alerts"]
    if (len(alerts) != 2 or report["summary"]["protected_losses"] != 2
            or any(alert["before_receivers"] != [AUDIT, ONCALL] or alert["after_receivers"] != [AUDIT]
                   or alert["removed_protected_receivers"] != [ONCALL] for alert in alerts)):
        raise ValueError("the prepared delivery did not reproduce the on-call receiver loss for both alerts")
    return fixture, *files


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
        "The first two changes test whether the payment page keeps its on-call receiver.", "",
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

    lines.extend(["", "### Changes that keep the same receiver names", "",
                  "| Proposed change | Payment page | Payment warning |",
                  "| --- | --- | --- |"])
    for stem, before, after, gate, field, evidence, change, page_result in (
        ("webhook-lost", "with-webhook.yml", "retire-audit.yml", "integration-removal", "integration_reductions",
         {"receiver": ONCALL, "integration": "webhook_configs", "before": 1, "after": 0},
         "Remove the on-call notification webhook", "Fail · `webhook_configs` fell from 1 to 0"),
        ("duplicate-match", "retire-audit.yml", "overlap.yml", "duplicate-match-increase", "duplicate_match_increases",
         {"receiver": ONCALL, "before": 1, "after": 2},
         "Add an overlapping on-call route", "Fail · `payments-oncall` matched twice, up from once"),
    ):
        report, files = replay_change(workspace, amtool, stem, before, after, ["--fail-on", gate], 1)
        page, warning = (capture["alerts"][0] for capture in report["webhooks"])
        if (report["summary"]["changed"] != 0 or page["after_receivers"] != [ONCALL]
                or page[field] != [evidence] or page["passed"] or not warning["passed"]
                or warning["after_receivers"] != [TRIAGE]):
            raise ValueError(f"{stem} did not reproduce the expected payment routing evidence")
        lines.append(f"| {change} | {page_result} | Pass · `{TRIAGE}` |")
        outputs.extend(files)

    gates = ["integration-removal", "duplicate-match-increase"]
    combined, files = replay_change(workspace, amtool, "combined", "with-webhook.yml", "overlap.yml",
                                    ["--fail-on", gates[0], "--fail-on", gates[1]], 1)
    page, warning = (capture["alerts"][0] for capture in combined["webhooks"])
    summary = combined["summary"]
    if (page["failed_gates"] != gates or warning["failed_gates"]
            or summary["failed_alerts"] != 1 or summary["changed"] != 0):
        raise ValueError("combined comparison did not identify both regressions on the payment page")
    lines.extend(["", f"When both changes ship together, {summary['failed_alerts']} of {summary['alerts']} alerts fails. "
                  f"The payment page loses its webhook and matches `{ONCALL}` twice. The warning passes."])
    outputs.extend(files)
    outputs.extend(replay_webhook_settings(workspace, amtool))
    lines.extend(["", f"Replacing the destination keeps one webhook on `{ONCALL}`. The integration count check passes. "
                  "The webhook target check fails for the payment page because its original destination is gone. "
                  "The warning passes."])
    lines.extend(["", f"Setting `send_resolved: false` keeps the firing notification on the same `{ONCALL}` webhook. "
                  "The page loses its configured recovery notification. The warning still passes."])
    outputs.extend(replay_api_snapshot(workspace, amtool))
    lines.extend(["", "### Start with an Alertmanager API snapshot", "",
                  "`retire-audit.yml` matched the recorded receivers for both alerts in `alerts.api.json`. "
                  "The prepared fixture, `api-capture.json`, keeps only `alertname` and `severity`. "
                  f"Replaying it against `stop.yml` sends the page only to `{AUDIT}` and the warning to `{TRIAGE}`."])
    files, evidence = replay_grafana_webhook(workspace, amtool)
    outputs.extend(files)
    lines.extend(["", "### Reduce a Grafana webhook to routing labels", "", evidence])
    outputs.extend(replay_delivery_webhook(workspace, amtool))
    lines.extend(["", "### Check the receiver recorded in a delivered webhook", "",
                  f"`oncall-delivery.webhook.json` records two alerts sent to `{ONCALL}`. "
                  f"`baseline.yml` matches both alerts to `{AUDIT}` and `{ONCALL}`, "
                  f"so it passes the recorded receiver check. Trying `stop.yml` as the historical baseline fails "
                  f"because both alerts match only `{AUDIT}`. No fixture is written for that attempt.", "",
                  f"`delivery-capture.json` keeps both alerts. When `stop.yml` is the proposed change, "
                  f"both lose `{ONCALL}`. See `delivery-replay.json` for each alert’s receiver sets."])
    markdown = ("\n".join(lines) + "\n").encode("utf-8")
    if destination is not None:
        (workspace / "review.md").write_bytes(markdown)
        export_example(workspace, destination, (*INPUTS, *outputs, "review.md"))
        print(f"Saved captures, configurations and routing reports in {destination}.", file=sys.stderr)
    sys.stdout.buffer.write(markdown)
    return 0
