"""Check captured alert labels against a local Alertmanager routing tree."""

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from candidate_review_report import code
from fixture_inputs import open_regular_input, reject_constant, unique_object
from incident_to_promtool import read_committed_file, resolve_commit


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


def webhook_labels(path, contents=None):
    try:
        if contents is None:
            contents = read_input(path)
        payload = json.loads(contents, object_pairs_hook=unique_object, parse_constant=reject_constant)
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


def evaluate_routes(config_path, config, declared, samples, amtool):
    executable = shutil.which(amtool)
    if not executable:
        raise ValueError(f"amtool executable not found: {amtool}. Install the Alertmanager tools or use --amtool PATH.")
    with TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        snapshot = root / "alertmanager.yml"
        snapshot.write_bytes(config)
        env = {**os.environ, "HOME": str(root), "XDG_CONFIG_HOME": str(root), "XDG_CONFIG_DIRS": str(root)}
        command = [executable, "--no-version-check", "--no-verbose", "--enable-feature=", "--output=simple",
                   "--timeout=30s", "config", "routes", "test", f"--config.file={snapshot}",
                   "--no-tree", "--verify.receivers="]
        for labels, location in samples:
            yield route_receivers(command, env, labels, declared, f"{config_path}, {location}")


def check_routing(webhook, config_path, expected, amtool):
    expected = sorted({receiver_name(value, "--expect-receiver") for value in expected})
    alerts = webhook_labels(webhook)
    config = read_input(config_path)
    declared = declared_receivers(config, config_path)
    samples = ((labels, f"alert {index}") for index, labels in enumerate(alerts, 1))
    results = evaluate_routes(config_path, config, declared, samples, amtool)
    rows = [{"index": index, "labels": labels, "receivers": receivers, "passed": receivers == expected}
            for index, (labels, receivers) in enumerate(zip(alerts, results, strict=True), 1)]
    return {"schema_version": 1, "passed": all(row["passed"] for row in rows),
            "expected_receivers": expected, "alerts": rows}


def receiver_names(receivers):
    return ", ".join(code(literal(name)) for name in receivers) or "—"


def routing_markdown(report):
    alerts = report["alerts"]
    count = sum(row["passed"] for row in alerts)
    lines = ["## Alertmanager routing", "", f"{count}/{len(alerts)} alerts matched the expected receiver set.",
             "", "Expected receivers are " + receiver_names(report["expected_receivers"]) + ".", "",
             "| Alert | Labels | Matched receivers | Result |", "| --- | --- | --- | --- |"]
    for row in alerts:
        result = "Pass" if row["passed"] else "Fail"
        lines.append(f"| {row['index']} | {code(literal(row['labels']))} | {receiver_names(row['receivers'])} | {result} |")
    return "\n".join(lines)


def routing_sources(sources, repo, kind, parse):
    """Read each distinct source once, preserving each input's original path label."""
    by_path = {}
    for path, commit in sources:
        path = str(path)
        key = (path, commit)
        if key not in by_path:
            contents = read_input(path) if commit is None else read_committed_file(repo, commit, path, kind)
            by_path[key] = hashlib.sha256(contents).hexdigest(), parse(path, contents)
        digest, data = by_path[key]
        info = {"path": path, "sha256": digest}
        if commit is not None:
            info["commit"] = commit
        yield info, data


def config_snapshot(path, contents):
    return contents, declared_receivers(contents, path)


def compare_routing(webhooks, before, after, fail_on, amtool, *, repo=".", before_ref=None, after_ref=None, webhook_ref=None):
    if fail_on not in ("any-change", "removal"):
        raise ValueError("fail_on must be any-change or removal")
    commits = {ref: resolve_commit(repo, ref) for ref in dict.fromkeys((before_ref, after_ref, webhook_ref)) if ref is not None}
    configs = [(before, commits.get(before_ref)), (after, commits.get(after_ref))]
    before_source, after_source = routing_sources(configs, repo, "Alertmanager config", config_snapshot)
    before_info, (before_config, before_names) = before_source
    after_info, (after_config, after_names) = after_source
    files = ((path, commits.get(webhook_ref)) for path in webhooks)
    captures = list(routing_sources(files, repo, "Alertmanager webhook", webhook_labels))
    if not captures:
        raise ValueError("supply at least one Alertmanager webhook")

    # Keep the first example of each label set for amtool and retain every original row for the report.
    samples = {}
    for source, alerts in captures:
        for index, labels in enumerate(alerts, 1):
            samples.setdefault(tuple(labels.items()), (labels, f"{source['path']}, alert {index}"))

    def evaluate(info, config, declared):
        receivers = evaluate_routes(info["path"], config, declared, samples.values(), amtool)
        return dict(zip(samples, receivers, strict=True))

    previous = evaluate(before_info, before_config, before_names)
    proposed = previous if before_config == after_config else evaluate(after_info, after_config, after_names)
    summary = {"alerts": 0, "changed": 0, "removed_from": 0}
    results = []
    for source, alerts in captures:
        rows = []
        for index, labels in enumerate(alerts, 1):
            key = tuple(labels.items())
            old, new = previous[key], proposed[key]
            added, removed = sorted(set(new).difference(old)), sorted(set(old).difference(new))
            changed = old != new
            rows.append({"index": index, "labels": labels, "before_receivers": old, "after_receivers": new,
                         "added_receivers": added, "removed_receivers": removed, "changed": changed,
                         "passed": not (changed if fail_on == "any-change" else removed)})
            summary["changed"] += changed
            summary["removed_from"] += bool(removed)
        summary["alerts"] += len(rows)
        results.append({**source, "alerts": rows})
    return {"schema_version": 1, "fail_on": fail_on,
            "passed": summary["changed" if fail_on == "any-change" else "removed_from"] == 0,
            "before": before_info, "after": after_info, "summary": summary, "webhooks": results}


def comparison_markdown(report, *, changed_only=False):
    def source_label(source):
        label = code(source["path"])
        return label + " at " + code(source["commit"]) if "commit" in source else label

    summary = report["summary"]
    verdict = "Passed" if report["passed"] else "Failed"
    noun = "alert" if summary["alerts"] == 1 else "alerts"
    lines = ["## Alertmanager routing comparison", "",
             f"**{verdict}** under the {code(report['fail_on'])} gate. "
             f"{summary['changed']} of {summary['alerts']} {noun} changed receivers. "
             f"{summary['removed_from']} lost at least one receiver.", "",
             "| Config | Source | SHA-256 |", "| --- | --- | --- |"]
    for side in ("before", "after"):
        source = report[side]
        lines.append(f"| {side.title()} | {source_label(source)} | {code(source['sha256'])} |")
    if changed_only:
        lines.extend(["", "Showing changed alert rows. The gate and totals cover every captured alert."])
    for source in report["webhooks"]:
        lines.extend(["", f"### {source_label(source)}", "", f"SHA-256 {code(source['sha256'])}"])
        alerts = source["alerts"]
        if changed_only:
            alerts = [row for row in alerts if row["changed"]]
            lines.extend(["", f"{len(alerts)}/{len(source['alerts'])} alerts changed receivers."])
            if not alerts:
                continue
        lines.extend(["", "| Alert | Labels | Before | After | Added | Removed | Gate |",
                      "| --- | --- | --- | --- | --- | --- | --- |"])
        for row in alerts:
            cells = [str(row["index"]), code(literal(row["labels"]))]
            cells.extend(receiver_names(row[field]) for field in
                         ("before_receivers", "after_receivers", "added_receivers", "removed_receivers"))
            cells.append("Pass" if row["passed"] else "Fail")
            lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def add_routing_options(parser):
    parser.add_argument("--amtool", default=os.environ.get("AMTOOL") or "amtool", metavar="PATH",
                        help="Alertmanager amtool executable (default: AMTOOL or amtool on PATH)")
    parser.add_argument("--format", choices=["markdown", "json"], default="markdown", help="report format (default: markdown)")


def compare_routing_main(argv) -> int:
    parser = argparse.ArgumentParser(prog="incident-to-promtool compare-routing",
                                     description="Compare Alertmanager receiver changes across captured webhooks.")
    parser.add_argument("webhooks", nargs="+", metavar="WEBHOOK.json", help="captured webhook JSON (one or more)")
    parser.add_argument("--before", required=True, metavar="FILE", help="baseline Alertmanager config")
    parser.add_argument("--after", required=True, metavar="FILE", help="proposed Alertmanager config")
    parser.add_argument("--fail-on", choices=["any-change", "removal"], default="any-change",
                        help="fail on any changed receiver set or only when a receiver is removed (default: any-change)")
    parser.add_argument("--changed-only", action="store_true", help="show only changed alert rows in the Markdown report")
    parser.add_argument("--before-ref", metavar="REF", help="read --before from this local Git revision")
    parser.add_argument("--after-ref", metavar="REF", help="read --after from this local Git revision")
    parser.add_argument("--webhook-ref", metavar="REF", help="read all webhook inputs from this local Git revision")
    parser.add_argument("--repo", type=Path, default=Path("."), metavar="DIR",
                        help="repository for Git inputs, whose paths are relative to its root (default: current directory)")
    add_routing_options(parser)
    args = parser.parse_args(argv)
    if args.changed_only and args.format != "markdown":
        parser.error("--changed-only requires Markdown output")
    try:
        report = compare_routing(args.webhooks, args.before, args.after, args.fail_on, args.amtool,
                                 repo=args.repo, before_ref=args.before_ref, after_ref=args.after_ref, webhook_ref=args.webhook_ref)
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.format == "json":
        # POSIX paths may contain surrogate-escaped bytes. Preserve them as JSON escapes.
        print(json.dumps(report, ensure_ascii=False, indent=2).encode("utf-8", "backslashreplace").decode("utf-8"))
    else:
        print(comparison_markdown(report, changed_only=args.changed_only))
    return 0 if report["passed"] else 1


def check_routing_main(argv) -> int:
    parser = argparse.ArgumentParser(prog="incident-to-promtool check-routing",
                                     description="Check the receiver set for each captured alert against a local Alertmanager config.")
    parser.add_argument("webhook", type=Path, metavar="WEBHOOK.json", help="captured Alertmanager webhook JSON")
    parser.add_argument("--config", type=Path, required=True, metavar="FILE", help="local Alertmanager configuration YAML")
    parser.add_argument("--expect-receiver", required=True, action="append", metavar="NAME",
                        help="expected receiver for every alert (repeat for an exact set)")
    add_routing_options(parser)
    args = parser.parse_args(argv)
    try:
        report = check_routing(args.webhook, args.config, args.expect_receiver, args.amtool)
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.format == "json" else routing_markdown(report))
    return 0 if report["passed"] else 1
