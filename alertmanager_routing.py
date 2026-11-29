"""Check captured alert labels against a local Alertmanager routing tree."""

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from candidate_review_report import code
from fixture_inputs import open_regular_input, reject_constant, unique_object


def read_input(path):
    try:
        with open_regular_input(path) as source:
            return source.read()
    except OSError as exc:
        raise ValueError(f"could not read {path}: {exc}") from exc


def utf8_string(value, label):
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a string")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError(f"{label} must be valid UTF-8") from exc
    return value


def receiver_name(value, label):
    name = utf8_string(value, label)
    if not name or any(char in name for char in ",\r\n"):
        raise ValueError(f"{label}: amtool lists receiver names separated by commas on one line. "
                         "Use nonempty names without commas or line breaks.")
    return name


def webhook_labels(path):
    try:
        payload = json.loads(read_input(path), object_pairs_hook=unique_object, parse_constant=reject_constant)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"could not read Alertmanager webhook {path}: {exc}") from exc
    if not isinstance(payload, dict) or payload.get("version", "4") != "4":
        raise ValueError(f"{path}: expected an Alertmanager webhook object (version '4' when supplied)")
    truncated = payload.get("truncatedAlerts", 0)
    if type(truncated) is not int or truncated != 0:
        raise ValueError(f"{path}: truncatedAlerts must be zero to check every alert")
    alerts = payload.get("alerts")
    if not isinstance(alerts, list) or not alerts:
        raise ValueError(f"{path}: expected a nonempty alerts array")
    rows = []
    for index, alert in enumerate(alerts, 1):
        location = f"{path}: alert {index}"
        labels = alert.get("labels") if isinstance(alert, dict) else None
        if not isinstance(labels, dict):
            raise ValueError(f"{location} requires a labels object with string values")
        for key, value in labels.items():
            if not utf8_string(key, f"{location} label name"):
                raise ValueError(f"{location}: label names must be nonempty")
            utf8_string(value, f"{location} label {key!r}")
        rows.append(dict(sorted(labels.items())))
    return rows


def declared_receivers(config, path):
    try:
        import yaml
    except ImportError as exc:
        raise ValueError("Routing checks require PyYAML 6. Install with python3 -m pip install 'PyYAML>=6,<7'.") from exc
    from rule_sweep import rule_yaml_types

    # Go decodes receiver names as strings, including plain YAML scalars such as 'on' or '0017'.
    loader, _ = rule_yaml_types(yaml)
    try:
        # Like amtool, read only the first document, even if later documents are malformed.
        with closing(yaml.load_all(config, Loader=loader)) as documents:
            document = next(documents, None)
    except yaml.YAMLError as exc:
        # Config lines can contain credentials. Report the parser position without the source excerpt.
        mark = getattr(exc, "problem_mark", None)
        position = f", line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        problem = getattr(exc, "problem", None) or type(exc).__name__
        raise ValueError(f"{path}{position}: invalid Alertmanager configuration YAML: {problem}") from exc
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"{path}: invalid Alertmanager configuration YAML ({type(exc).__name__})") from exc
    receivers = document.get("receivers") if isinstance(document, dict) else None
    if not isinstance(receivers, list) or not receivers:
        raise ValueError(f"{path}: expected a nonempty receivers list")
    return {receiver_name(row.get("name") if isinstance(row, dict) else None,
                          f"{path}: receiver {index} name") for index, row in enumerate(receivers, 1)}


def literal(value):
    return json.dumps(value, ensure_ascii=False)


def route_receivers(command, env, labels, declared, location):
    # Each matcher is one argv entry. Quoting both operands preserves literal UTF-8 and delimiters.
    matchers = [f"{literal(key)}={literal(value)}" for key, value in labels.items()]
    try:
        result = subprocess.run([*command, "--", *matchers], capture_output=True, env=env, timeout=35)
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"{location}: amtool config routes test timed out after {exc.timeout}s") from exc
    except OSError as exc:
        raise ValueError(f"{location}: could not execute amtool: {exc}") from exc
    if result.returncode:
        reason = result.stderr.decode("utf-8", "replace").strip() or f"exit status {result.returncode}"
        raise ValueError(f"{location}: amtool config routes test failed: {reason}")
    try:
        # amtool prints any compatibility logs before its final comma-separated receiver line.
        line = result.stdout.removesuffix(b"\n").removesuffix(b"\r").rsplit(b"\n", 1)[-1].decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{location}: amtool returned invalid UTF-8 receiver names") from exc
    receivers = set(line.split(","))
    if not receivers <= declared:
        raise ValueError(f"{location}: amtool returned an empty or undeclared receiver name")
    return sorted(receivers)


def check_routing(webhook, config_path, expected, amtool):
    expected = sorted({receiver_name(value, "--expect-receiver") for value in expected})
    alerts = webhook_labels(webhook)
    config = read_input(config_path)
    declared = declared_receivers(config, config_path)
    executable = shutil.which(amtool)
    if not executable:
        raise ValueError(f"amtool executable not found: {amtool}. Install the Alertmanager tools or use --amtool PATH.")
    rows = []
    with TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        snapshot = root / "alertmanager.yml"
        snapshot.write_bytes(config)
        env = {**os.environ, "HOME": str(root), "XDG_CONFIG_HOME": str(root), "XDG_CONFIG_DIRS": str(root)}
        command = [executable, "--no-version-check", "--no-verbose", "--enable-feature=", "--output=simple",
                   "--timeout=30s", "config", "routes", "test", f"--config.file={snapshot}",
                   "--no-tree", "--verify.receivers="]
        for index, labels in enumerate(alerts, 1):
            receivers = route_receivers(command, env, labels, declared, f"{config_path}, alert {index}")
            rows.append({"index": index, "labels": labels, "receivers": receivers, "passed": receivers == expected})
    return {"schema_version": 1, "passed": all(row["passed"] for row in rows),
            "expected_receivers": expected, "alerts": rows}


def routing_markdown(report):
    def names(receivers):
        return ", ".join(code(literal(name)) for name in receivers)

    alerts = report["alerts"]
    count = sum(row["passed"] for row in alerts)
    lines = ["## Alertmanager routing", "", f"{count}/{len(alerts)} alerts matched the expected receiver set.",
             "", "Expected receivers are " + names(report["expected_receivers"]) + ".", "",
             "| Alert | Labels | Matched receivers | Result |", "| --- | --- | --- | --- |"]
    for row in alerts:
        result = "Pass" if row["passed"] else "Fail"
        lines.append(f"| {row['index']} | {code(literal(row['labels']))} | {names(row['receivers'])} | {result} |")
    return "\n".join(lines)


def check_routing_main(argv) -> int:
    parser = argparse.ArgumentParser(prog="incident-to-promtool check-routing",
                                     description="Check the receiver set for each captured alert against a local Alertmanager config.")
    parser.add_argument("webhook", type=Path, metavar="WEBHOOK.json", help="captured Alertmanager webhook JSON")
    parser.add_argument("--config", type=Path, required=True, metavar="FILE", help="local Alertmanager configuration YAML")
    parser.add_argument("--expect-receiver", required=True, action="append", metavar="NAME",
                        help="expected receiver for every alert (repeat for an exact set)")
    parser.add_argument("--amtool", default=os.environ.get("AMTOOL") or "amtool", metavar="PATH",
                        help="Alertmanager amtool executable (default: AMTOOL or amtool on PATH)")
    parser.add_argument("--format", choices=["markdown", "json"], default="markdown", help="report format (default: markdown)")
    args = parser.parse_args(argv)
    try:
        report = check_routing(args.webhook, args.config, args.expect_receiver, args.amtool)
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.format == "json" else routing_markdown(report))
    return 0 if report["passed"] else 1
