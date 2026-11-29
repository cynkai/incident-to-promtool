"""Replay the payment incident with a recording rule on each side of its alert."""

import argparse
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

import yaml


CLI = [sys.executable, str(Path(__file__).resolve().parents[1] / "incident_to_promtool.py")]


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


def prepare(results, promtool):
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
    args = parser.parse_args()
    if args.verify_diagnostics:
        verify_diagnostics(args.results / "named-rules")
    else:
        prepare(args.results, args.promtool)
