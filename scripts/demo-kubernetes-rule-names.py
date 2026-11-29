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


def replay_changed_fields(destination, promtool):
    with (destination / "field-replay.md").open("wb") as markdown:
        replay = subprocess.run([
            *CLI, "compare", "payment.test.yml", "--capture-summary", "capture.json", "--rule-format", "kubernetes",
            "--before", "candidate.yml", "--after", "changed-fields.yml", "--timeline-alertname", "PaymentErrorsHigh",
            "--timeline-end", "10m", "--timeline-fire-by", "7m", "--promtool", promtool,
            "--json-report", "field-replay.json", "--junit-report", "field-replay.xml",
        ], cwd=destination, stdout=markdown)
    if replay.returncode != 1:
        raise SystemExit(f"Expected the edited payment rule to miss its deadline, got exit {replay.returncode}.")
    report = json.loads((destination / "field-replay.json").read_bytes())
    checkpoints = report["summary"]
    timeline = report["timeline"]
    group, = timeline["groups"]
    gate, = timeline["deadline_gate"]["groups"]
    changes = report["fixtures"][0]["changes"]
    if (checkpoints["before"] != {"matched": 2, "total": 2} or checkpoints["after"] != {"matched": 1, "total": 2}
            or [(c["change"], c["offset_ms"]) for c in changes] != [("newly_failed", 420_000)]
            or group["before"]["first_firing_offset_ms"] != 330_000 or group["after"]["firing_ticks"] != 0
            or timeline["end_offset_ms"] != 600_000 or gate["status"] != "missing_after"):
        raise SystemExit("Expected the reviewed alert to fire at 5m30s and the edited alert to remain quiet through 10m.")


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
    for filename, resources in (
        ("before.yml", [requests, before, errors]),
        ("candidate.yml", [requests, after, errors]),
        ("without-payment.yml", [requests, errors]),
        ("changed-fields.yml", [requests, changed, errors]),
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
    replay_changed_fields(destination, promtool)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", type=Path, help="Kubernetes demo directory containing the incident and both alert manifests")
    parser.add_argument("--promtool", default="promtool")
    args = parser.parse_args()
    prepare(args.results, args.promtool)
