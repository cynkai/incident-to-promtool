"""Replay the payment incident with a recording rule on each side of its alert."""

import argparse
from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess
import sys

import yaml


ROOT = Path(__file__).resolve().parents[1]
CLI = [sys.executable, str(ROOT / "incident_to_promtool.py")]


def recording(name, metric, expression):
    return {
        "apiVersion": "monitoring.coreos.com/v1",
        "kind": "PrometheusRule",
        "metadata": {"namespace": "monitoring", "name": name},
        "spec": {"groups": [{"name": name, "rules": [{"record": metric, "expr": expression}]}]},
    }


def replay_edit(destination, promtool, source, report_name, first_firing_ms, firing_ticks, deadline_status):
    with (destination / f"{report_name}.md").open("wb") as markdown:
        replay = subprocess.run([
            *CLI, "compare", "payment.test.yml", "--capture-summary", "capture.json", "--rule-format", "kubernetes",
            "--before", "candidate.yml", "--after", source, "--timeline-alertname", "PaymentErrorsHigh",
            "--timeline-end", "10m", "--timeline-fire-by", "7m", "--promtool", promtool,
            "--json-report", f"{report_name}.json", "--junit-report", f"{report_name}.xml",
        ], cwd=destination, stdout=markdown)
    if replay.returncode != 1:
        raise SystemExit(f"Expected {source} to fail the 7m checkpoint, got exit {replay.returncode}.")
    report = json.loads((destination / f"{report_name}.json").read_bytes())
    checkpoints = report["summary"]
    timeline = report["timeline"]
    group, = timeline["groups"]
    gate, = timeline["deadline_gate"]["groups"]
    changes = report["fixtures"][0]["changes"]
    if (checkpoints["before"] != {"matched": 2, "total": 2} or checkpoints["after"] != {"matched": 1, "total": 2}
            or [(c["change"], c["offset_ms"]) for c in changes] != [("newly_failed", 420_000)]
            or group["before"]["first_firing_offset_ms"] != 330_000 or group["after"]["firing_ticks"] != firing_ticks
            or group["after"]["first_firing_offset_ms"] != first_firing_ms or timeline["end_offset_ms"] != 600_000
            or gate["status"] != deadline_status):
        raise SystemExit(f"Unexpected checkpoint or firing time in {report_name}.json.")


def write_routing_reports(directory, command, name, expected_status):
    for output_format, extension in (("json", "json"), ("markdown", "md")):
        with (directory / f"{name}.{extension}").open("wb") as output:
            result = subprocess.run([*CLI, *command, "--format", output_format], cwd=directory, stdout=output)
        if result.returncode != expected_status:
            raise SystemExit(f"Expected exit {expected_status} for {name}, got {result.returncode}.")
    return json.loads((directory / f"{name}.json").read_bytes())


def verify_audit_comparison(report, keeps_oncall, fail_on):
    page_receivers = ["payments-audit", "payments-oncall"] if keeps_oncall else ["payments-audit"]
    page_removed = [] if keeps_oncall else ["payments-oncall"]
    passed = keeps_oncall and fail_on == "removal"
    if (report["fail_on"] != fail_on or report["passed"] is not passed
            or report["summary"] != {"alerts": 2, "changed": 1, "removed_from": len(page_removed)}):
        raise SystemExit("Unexpected audit routing gate result.")
    observed = []
    for webhook in report["webhooks"]:
        alert, = webhook["alerts"]
        observed.append((webhook["path"], alert["before_receivers"], alert["after_receivers"],
                         alert["added_receivers"], alert["removed_receivers"], alert["changed"], alert["passed"]))
    expected = [
        ("reviewed.webhook.json", ["payments-oncall"], page_receivers, ["payments-audit"], page_removed, True, passed),
        ("edited.webhook.json", ["payments-triage"], ["payments-triage"], [], [], False, True),
    ]
    if observed != expected:
        raise SystemExit("Expected only the page alert's receivers to change.")


def compare_audit_routes(directory, amtool):
    fixed = directory / "audit-continue.yml"
    shutil.copyfile(ROOT / "demo/payment-routing-audit.yml", fixed)
    stopped = yaml.safe_load(fixed.read_bytes())
    audit_route = stopped["route"]["routes"][0]
    if audit_route["receiver"] != "payments-audit" or audit_route.pop("continue") is not True:
        raise SystemExit("The first audit route must continue to its on-call sibling.")
    (directory / "audit-stop.yml").write_text(yaml.safe_dump(stopped, sort_keys=False), encoding="utf-8")
    command = ["compare-routing", "reviewed.webhook.json", "edited.webhook.json",
               "--before", "alertmanager.yml", "--amtool", amtool]
    for name, keeps_oncall in (("audit-stop", False), ("audit-continue", True)):
        report = write_routing_reports(directory, [*command, "--after", f"{name}.yml", "--fail-on", "removal"],
                                       name, expected_status=0 if keeps_oncall else 1)
        verify_audit_comparison(report, keeps_oncall, "removal")

    strict = subprocess.run([*CLI, *command, "--after", "audit-continue.yml", "--fail-on", "any-change",
                             "--format", "json"], cwd=directory, stdout=subprocess.PIPE)
    if strict.returncode != 1:
        raise SystemExit(f"Expected the any-change gate to reject the added audit receiver, got exit {strict.returncode}.")
    verify_audit_comparison(json.loads(strict.stdout), True, "any-change")


def check_payment_routing(destination, promtool, amtool):
    routing = destination / "routing"
    routing.mkdir()
    shutil.copyfile(ROOT / "demo/payment-routing.yml", routing / "alertmanager.yml")
    subprocess.run([*CLI, "export-rules", "../changed-metadata.yml", "--output-dir", "edited-rules"],
                   cwd=routing, check=True)

    original_fixture = json.loads((destination / "payment.test.yml").read_bytes())
    for version, native in (("reviewed", "../native-candidate"), ("edited", "edited-rules")):
        fixture = deepcopy(original_fixture)
        group, = fixture["tests"]
        checkpoint, = [row for row in group["alert_rule_test"]
                       if row["eval_time"] == "420s" and row["alertname"] == "PaymentErrorsHigh"]
        fixture["rule_files"] = [f"{native}/rules-{i}.yml" for i in (1, 2, 3)]
        payment_group, = yaml.safe_load((routing / fixture["rule_files"][1]).read_bytes())["groups"]
        alert, = payment_group["rules"]
        checkpoint["exp_alerts"] = [{"exp_labels": alert["labels"], "exp_annotations": alert["annotations"]}]
        group["alert_rule_test"] = [checkpoint]
        (routing / f"{version}-7m.test.yml").write_text(json.dumps(fixture, indent=2) + "\n", encoding="utf-8")

    subprocess.run([promtool, "test", "rules", "reviewed-7m.test.yml", "edited-7m.test.yml"], cwd=routing, check=True)
    for version, receiver in (("reviewed", "payments-oncall"), ("edited", "payments-triage")):
        tested = json.loads((routing / f"{version}-7m.test.yml").read_bytes())
        checkpoint, = tested["tests"][0]["alert_rule_test"]
        firing, = checkpoint["exp_alerts"]
        labels = {**firing["exp_labels"], "alertname": checkpoint["alertname"]}
        webhook = {"alerts": [{"labels": labels, "annotations": firing["exp_annotations"]}]}
        name = f"{version}.webhook.json"
        (routing / name).write_text(json.dumps(webhook, indent=2) + "\n", encoding="utf-8")
        passed = receiver == "payments-oncall"
        report = write_routing_reports(routing, ["check-routing", name, "--config", "alertmanager.yml",
                                       "--expect-receiver", "payments-oncall", "--amtool", amtool],
                                       f"{version}-route", expected_status=0 if passed else 1)
        observed, = report["alerts"]
        if (report["passed"] is not passed or report["expected_receivers"] != ["payments-oncall"]
                or observed["labels"] != labels or observed["receivers"] != [receiver] or observed["passed"] is not passed):
            raise SystemExit(f"Expected the tested {version} alert to match {receiver}.")
    compare_audit_routes(routing, amtool)


def prepare(results, promtool, amtool):
    destination = results / "named-rules"
    destination.mkdir()
    requests = recording("payment-request-series", "payment:request_series", "count(payment_http_requests_total)")
    errors = recording("payment-error-series", "payment:error_series", 'count(payment_http_requests_total{code="500"})')
    before = yaml.safe_load((results / "before.yml").read_bytes())
    after = yaml.safe_load((results / "after.yml").read_bytes())
    changed = deepcopy(after)
    changed["spec"]["groups"][0]["rules"][0].update({
        "expr": 'sum(rate(payment_http_requests_total{code="500"}[2m])) > 2',
        "for": "4m",
    })
    metadata = deepcopy(after)
    alert = metadata["spec"]["groups"][0]["rules"][0]
    alert["labels"]["severity"] = "warning"
    del alert["annotations"]["summary"]
    alert["annotations"]["runbook_url"] = "https://example.com/runbooks/payment-errors"
    for filename, resources in (
        ("before.yml", [requests, before, errors]),
        ("candidate.yml", [requests, after, errors]),
        ("without-payment.yml", [requests, errors]),
        ("changed-fields.yml", [requests, changed, errors]),
        ("changed-metadata.yml", [requests, metadata, errors]),
    ):
        manifest = {"apiVersion": "v1", "kind": "List", "items": resources}
        (destination / filename).write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")

    subprocess.run([*CLI, "export-rules", "candidate.yml", "--output-dir", "native-candidate"], cwd=destination, check=True)
    with (destination / "capture.json").open("wb") as capture:
        subprocess.run([
            *CLI, "../demo.json", "--matrix", "../incident.matrix.json", "--output", "payment.test.yml",
            "--rule-file", "native-candidate/rules-1.yml", "--rule-file", "native-candidate/rules-2.yml",
            "--rule-file", "native-candidate/rules-3.yml", "--summary-format", "json",
        ], cwd=destination, stdout=capture, check=True)
    subprocess.run([promtool, "test", "rules", "payment.test.yml"], cwd=destination, check=True)
    with (destination / "review.md").open("wb") as markdown:
        subprocess.run([
            *CLI, "compare-candidates", "payment.test.yml", "--capture-summary", "capture.json", "--rule-format", "kubernetes",
            "--before", "before.yml", "--candidate", "PaymentErrorsHigh 2m", "candidate.yml", "--timeline-alertname",
            "PaymentErrorsHigh", "--timeline-end", "10m", "--timeline-fire-by", "7m", "--promtool", promtool,
            "--export-passing", "passing-rules.zip", "--include-baseline", "--include-evidence",
            "--json-report", "review.json", "--junit-report", "review.xml",
        ], cwd=destination, stdout=markdown, check=True)
    replay_edit(destination, promtool, "changed-fields.yml", "field-replay",
                first_firing_ms=None, firing_ticks=0, deadline_status="missing_after")
    replay_edit(destination, promtool, "changed-metadata.yml", "metadata-replay",
                first_firing_ms=330_000, firing_ticks=10, deadline_status="passed")
    if amtool is not None:
        check_payment_routing(destination, promtool, amtool)


def verify_diagnostics(directory):
    missing = json.loads((directory / "current.json").read_bytes())
    expected = {"kind": "alert", "name": "PaymentErrorsHigh", "reference_count": 1, "current_count": 0}
    if missing["rule_names"] != {"reference": "candidate", "changes": [expected]}:
        raise SystemExit("Expected only PaymentErrorsHigh to be missing.")
    first, shifted, absent = missing["files"]
    if (first["match"] != "both" or shifted["match"] != "neither" or absent["current_sha256"] is not None
            or shifted["current_sha256"] != absent["candidate_sha256"]):
        raise SystemExit("Expected the later recording rule to move from slot three to slot two.")

    identity = {"group": "payment", "kind": "alert", "name": "PaymentErrorsHigh"}
    expression = 'sum(rate(payment_http_requests_total{code="500"}[2m])) > '
    expected_changes = {
        "current-fields.json": [
            {"field": "expr", "reference_value": expression + "1", "current_value": expression + "2"},
            {"field": "for", "reference_value": "2m", "current_value": "4m"},
        ],
        "current-metadata.json": [
            {"field": "labels", "key": "severity", "reference_value": "page", "current_value": "warning"},
            {"field": "annotations", "key": "runbook_url", "reference_value": None,
             "current_value": "https://example.com/runbooks/payment-errors"},
            {"field": "annotations", "key": "summary",
             "reference_value": "Payment service is returning HTTP 500 responses", "current_value": None},
        ],
    }
    for filename, changes in expected_changes.items():
        report = json.loads((directory / filename).read_bytes())
        fields = {"reference": "candidate", "changes": [identity | change for change in changes], "unpaired": []}
        if report["rule_names"] != {"reference": "candidate", "changes": []} or report["rule_fields"] != fields:
            raise SystemExit(f"Unexpected rule name or field changes in {filename}.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", type=Path, help="Kubernetes demo directory containing the incident and both alert manifests")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--promtool", default="promtool")
    mode.add_argument("--verify-diagnostics", action="store_true", help="verify the three saved rule-state action reports")
    parser.add_argument("--amtool", help="also check the receiver for each firing alert using this amtool executable")
    args = parser.parse_args()
    if args.verify_diagnostics:
        verify_diagnostics(args.results / "named-rules")
    else:
        prepare(args.results, args.promtool, args.amtool)
