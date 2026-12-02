"""Check captured alert labels against a local Alertmanager routing tree."""

import argparse
from collections import Counter
from collections.abc import Sequence
from contextlib import closing
import hashlib
from io import UnsupportedOperation
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
from tempfile import SpooledTemporaryFile, TemporaryDirectory
from xml.etree import ElementTree

from candidate_review_report import code
from fixture_inputs import open_regular_input, reject_constant, unique_object
from incident_to_promtool import (
    XML_INVALID, committed_blob_inventory, committed_entry_metadata, git_blob_batch,
    read_committed_file, resolve_commit, serialize_junit, validate_committed_path, write_reports,
)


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


def read_routing_json(path, contents, kind):
    try:
        if contents is None:
            contents = read_input(path)
        return json.loads(contents, object_pairs_hook=unique_object, parse_constant=reject_constant)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"could not read {kind} {path}: {exc}") from exc


def read_webhook(path, contents=None):
    payload = read_routing_json(path, contents, "Alertmanager webhook")
    if isinstance(payload, list):
        raise ValueError(f"{path}: expected an Alertmanager webhook object, received a JSON array. "
                         "For an Alertmanager API export, use prepare-routing-capture with --input-format alertmanager-api.")
    if (isinstance(payload, dict) and payload.get("version") == "1"
            and isinstance(payload.get("alerts"), list) and "truncatedAlerts" in payload):
        raise ValueError(f"{path}: to replay a Grafana v1 webhook, run "
                         "incident-to-promtool prepare-routing-capture INPUT.json --input-format grafana-webhook")
    if not isinstance(payload, dict) or payload.get("version", "4") != "4":
        raise ValueError(f"{path}: expected an Alertmanager webhook object (version '4' when supplied)")
    truncated = payload.get("truncatedAlerts", 0)
    if type(truncated) is not int or truncated != 0:
        raise ValueError(f"{path}: truncatedAlerts must be zero to check every alert")
    return alert_labels(path, payload.get("alerts")), payload.get("receiver")


def webhook_labels(path, contents=None):
    labels, _ = read_webhook(path, contents)
    return labels


def alert_labels(path, alerts):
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


def webhook_target_counts(entries, *, resolved_only=False):
    targets = Counter()
    if isinstance(entries, list):
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            if resolved_only:
                # Go defaults an omitted webhook flag to true and decodes an explicit null as false.
                # The YAML loader preserves scalar spellings; amtool validates types and casing.
                flag = entry.get("send_resolved", "true")
                if not isinstance(flag, str) or flag.lower() not in ("y", "yes", "true", "on"):
                    continue
            for field in ("url", "url_file"):
                value = entry.get(field)
                if isinstance(value, str) and value:
                    targets[field, value] += 1
    return targets


def receiver_inventory(config, path, *, include_parser_detail=True, target_gates=()):
    try:
        import yaml
    except ImportError as exc:
        raise ValueError("Routing checks require PyYAML 6. Install with python3 -m pip install 'PyYAML>=6,<7'.") from exc
    from rule_sweep import rule_yaml_types

    # Go decodes receiver names as strings, including plain YAML scalars such as 'on' or '0017'.
    loader, _ = rule_yaml_types(yaml, merge_in_source_order=True)
    try:
        # Like amtool, read only the first document, even if later documents are malformed.
        with closing(yaml.load_all(config, Loader=loader)) as documents:
            document = next(documents, None)
    except yaml.YAMLError as exc:
        # Config lines can contain credentials. Report the parser position without the source excerpt.
        mark = getattr(exc, "problem_mark", None)
        position = f", line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        problem = getattr(exc, "problem", None) if include_parser_detail else None
        problem = problem or type(exc).__name__
        raise ValueError(f"{path}{position}: invalid Alertmanager configuration YAML: {problem}") from exc
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"{path}: invalid Alertmanager configuration YAML ({type(exc).__name__})") from exc
    receivers = document.get("receivers") if isinstance(document, dict) else None
    if not isinstance(receivers, list) or not receivers:
        raise ValueError(f"{path}: expected a nonempty receivers list")
    integrations = {}
    webhook_targets = {gate: {} for gate in target_gates}
    for index, row in enumerate(receivers, 1):
        name = receiver_name(row.get("name") if isinstance(row, dict) else None, f"{path}: receiver {index} name")
        # amtool validates the integration schemas when it evaluates the config.
        integrations[name] = {kind: len(entries) for kind, entries in row.items()
                              if isinstance(kind, str) and kind.endswith("_configs") and isinstance(entries, list)}
        for gate, by_receiver in webhook_targets.items():
            by_receiver[name] = webhook_target_counts(row.get("webhook_configs"), resolved_only=gate == "resolved-webhook-loss")
    return integrations, webhook_targets


def receiver_integrations(config, path, *, include_parser_detail=True):
    integrations, _ = receiver_inventory(config, path, include_parser_detail=include_parser_detail)
    return integrations


def declared_receivers(config, path, *, include_parser_detail=True):
    return set(receiver_integrations(config, path, include_parser_detail=include_parser_detail))


def literal(value):
    return json.dumps(value, ensure_ascii=False)


def route_receivers(command, env, labels, declared, location, *, include_tool_stderr=True, include_match_counts=False):
    # Each matcher is one argv entry. Quoting both operands preserves literal UTF-8 and delimiters.
    matchers = [f"{literal(key)}={literal(value)}" for key, value in labels.items()]
    try:
        result = subprocess.run([*command, "--", *matchers], capture_output=True, env=env, timeout=35)
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"{location}: amtool config routes test timed out after {exc.timeout}s") from exc
    except OSError as exc:
        raise ValueError(f"{location}: could not execute amtool: {exc}") from exc
    if result.returncode:
        # amtool can echo raw matcher values in an error. Capture preparation omits those diagnostics.
        detail = result.stderr.decode("utf-8", "replace").strip() if include_tool_stderr else ""
        reason = detail or f"exit status {result.returncode}"
        raise ValueError(f"{location}: amtool config routes test failed: {reason}")
    try:
        # amtool prints any compatibility logs before its final comma-separated receiver line.
        line = result.stdout.removesuffix(b"\n").removesuffix(b"\r").rsplit(b"\n", 1)[-1].decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{location}: amtool returned invalid UTF-8 receiver names") from exc
    # Each name is one matched route. Sibling routes can select the same receiver.
    counts = Counter(line.split(","))
    if not counts.keys() <= declared:
        raise ValueError(f"{location}: amtool returned an empty or undeclared receiver name")
    if include_match_counts:
        return dict(sorted(counts.items()))
    return sorted(counts)


def evaluate_routes(config_path, config, declared, samples, amtool, *, include_tool_stderr=True, include_match_counts=False):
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
            yield route_receivers(command, env, labels, declared, f"{config_path}, {location}",
                                  include_tool_stderr=include_tool_stderr, include_match_counts=include_match_counts)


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


def routing_source(path, commit, contents, parse):
    info = {"path": path, "sha256": hashlib.sha256(contents).hexdigest()}
    if commit is not None:
        info["commit"] = commit
    return info, parse(path, contents)


def routing_sources(sources, repo, kind, parse):
    """Read each distinct source once, preserving each input's original path label."""
    by_path = {}
    for path, commit in sources:
        path = str(path)
        key = (path, commit)
        if key not in by_path:
            contents = read_input(path) if commit is None else read_committed_file(repo, commit, path, kind)
            by_path[key] = routing_source(path, commit, contents, parse)
        yield by_path[key]


def plain_directory(entry):
    # Windows directory junctions also redirect traversal.
    return stat.S_ISDIR(entry.st_mode) and not (getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def local_webhook_at(path, dir_fd):
    name = path if dir_fd is None else path.name
    expected = os.lstat(name, dir_fd=dir_fd)
    if not stat.S_ISREG(expected.st_mode):
        return None

    def open_child(filename, flags):
        flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        return os.open(filename, flags, dir_fd=dir_fd)

    try:
        with open(name, "rb", opener=open_child) as source:
            if not os.path.samestat(expected, os.fstat(source.fileno())):
                raise ValueError(f"webhook file {str(path)!r} changed during directory discovery")
            return routing_source(str(path), None, source.read(), webhook_labels)
    except OSError as exc:
        raise ValueError(f"could not read webhook {path}: {exc}") from exc


def local_directory_webhooks(directory):
    root = Path(directory)
    if ".git" in root.absolute().parts:
        raise ValueError(f"webhook directory {directory!r} is inside Git metadata")
    if not all(plain_directory(path.lstat()) for path in (root, *root.parents)):
        raise ValueError(f"webhook directory {directory!r} must be a directory without symlinks")

    def raise_walk_error(exc):
        raise exc

    # fwalk pins each scanned directory while its children are opened. Fall back to
    # the path-based walk on platforms without directory descriptors.
    if hasattr(os, "fwalk"):
        walk = os.fwalk(root, onerror=raise_walk_error)
    else:
        walk = ((*row, None) for row in os.walk(root, onerror=raise_walk_error))
    captures = []
    for parent, dirs, files, dir_fd in walk:
        parent = Path(parent)
        base = parent if dir_fd is None else Path(".")
        dirs[:] = [name for name in dirs if name != ".git" and plain_directory(os.lstat(base / name, dir_fd=dir_fd))]
        for name in files:
            if os.fsencode(name).lower().endswith(b".json"):
                capture = local_webhook_at(parent / name, dir_fd)
                if capture is not None:
                    captures.append(capture)
    return sorted(captures, key=lambda capture: os.fsencode(capture[0]["path"]))


def webhook_blob_ids(repo, commit, directory, *, allow_missing):
    inventory = committed_blob_inventory(repo, commit, directory, b".json")
    if not inventory and directory != ".":
        metadata = committed_entry_metadata(repo, commit, directory)
        if metadata is None and allow_missing:
            return {}
        if metadata is None or metadata.split()[1] != b"tree":
            raise ValueError(f"webhook directory {directory!r} is not a directory at Git commit {commit}")
    blobs = {}
    for name, metadata in inventory.items():
        mode, _, oid = metadata.split()
        if mode in (b"100644", b"100755"):
            blobs[name] = oid
    return blobs


def committed_directory_webhooks(repo, commit, directory, include_commit):
    if directory != ".":
        validate_committed_path(directory, "webhook directory")
    baseline = webhook_blob_ids(repo, commit, directory, allow_missing=include_commit is not None)
    selection = [(name, baseline[name], commit) for name in sorted(baseline)]
    if include_commit is not None and include_commit != commit:
        included = webhook_blob_ids(repo, include_commit, directory, allow_missing=True)
        selection.extend((name, included[name], include_commit) for name in sorted(included)
                         if included[name] != baseline.get(name))
    captures = []
    with git_blob_batch(repo) as copy_blob:
        for name, oid, revision in selection:
            path = os.fsdecode(name)
            with SpooledTemporaryFile(max_size=1024 * 1024) as data:
                copy_blob(oid.decode("ascii"), data)
                data.seek(0)
                try:
                    capture = routing_source(path, revision, data.read(), webhook_labels)
                except ValueError as exc:
                    raise ValueError(f"{exc} (Git commit {revision})") from exc
                captures.append(capture)
    return captures, len(selection) - len(baseline)


def reduced_integrations(before, after):
    """Index reductions by receiver once for all alerts in the replay."""
    reductions = {}
    for receiver in before.keys() & after.keys():
        changes = []
        for kind, count in sorted(before[receiver].items()):
            remaining = after[receiver].get(kind, 0)
            if remaining < count:
                changes.append({"receiver": receiver, "integration": kind, "before": count, "after": remaining})
        reductions[receiver] = changes
    return reductions


def lost_webhook_targets(before, after):
    """Reduce private references to counts before constructing any alert rows."""
    losses = {}
    for name, previous in before.items():
        current = after.get(name, Counter())
        removed = (previous - current).total()
        if removed:
            losses[name] = {"receiver": name, "before": previous.total(), "after": current.total(), "removed": removed}
    return losses


ROUTING_GATE_COUNTS = {"any-change": "changed", "removal": "removed_from", "protected-removal": "protected_losses",
                       "integration-removal": "integration_failures", "duplicate-match-increase": "duplicate_match_increases",
                       "webhook-target-removal": "webhook_target_failures", "resolved-webhook-loss": "resolved_webhook_failures"}

WEBHOOK_LOSS_FIELDS = {"webhook-target-removal": "webhook_target_losses", "resolved-webhook-loss": "resolved_webhook_losses"}


def normalize_routing_gates(fail_on):
    """Return the selected gates once each, in the order the caller supplied them."""
    if isinstance(fail_on, str):
        fail_on = (fail_on,)
    if not isinstance(fail_on, Sequence) or not fail_on:
        raise ValueError("fail_on requires at least one routing gate")
    for gate in fail_on:
        if not isinstance(gate, str) or gate not in ROUTING_GATE_COUNTS:
            raise ValueError(f"fail_on must be one of {', '.join(ROUTING_GATE_COUNTS)}")
    return tuple(dict.fromkeys(fail_on))


def compare_routing(webhooks, before, after, fail_on, amtool, *, repo=".", before_ref=None, after_ref=None,
                    webhook_ref=None, webhook_dir=None, include_webhook_ref=None, protected_receivers=()):
    gates = normalize_routing_gates(fail_on)
    combined = len(gates) > 1
    check_integrations = "integration-removal" in gates
    check_duplicates = "duplicate-match-increase" in gates
    target_gates = [gate for gate in gates if gate in WEBHOOK_LOSS_FIELDS]
    include_diagnostics = not (check_integrations or target_gates)
    protected = {receiver_name(name, "--protect-receiver") for name in protected_receivers}
    if "protected-removal" in gates and not protected:
        raise ValueError("--fail-on protected-removal requires at least one --protect-receiver NAME")
    if protected and "protected-removal" not in gates:
        raise ValueError("--protect-receiver requires --fail-on protected-removal")
    webhooks = tuple(webhooks)
    if include_webhook_ref is not None and (webhook_dir is None or webhook_ref is None or webhooks):
        raise ValueError("--include-webhook-ref requires --webhook-dir and --webhook-ref without positional webhook files")
    if webhook_dir is None and not webhooks:
        raise ValueError("supply at least one Alertmanager webhook or --webhook-dir")
    if webhook_dir is not None and webhooks:
        raise ValueError("supply either webhook files or --webhook-dir")
    refs = (before_ref, after_ref, webhook_ref, include_webhook_ref)
    commits = {ref: resolve_commit(repo, ref) for ref in dict.fromkeys(refs) if ref is not None}
    configs = [(before, commits.get(before_ref)), (after, commits.get(after_ref))]

    def config_snapshot(path, contents):
        integrations, targets = receiver_inventory(contents, path, include_parser_detail=include_diagnostics,
                                                   target_gates=target_gates)
        return contents, integrations, targets

    before_source, after_source = routing_sources(configs, repo, "Alertmanager config", config_snapshot)
    before_info, (before_config, before_integrations, before_targets) = before_source
    after_info, (after_config, after_integrations, after_targets) = after_source
    commit = commits.get(webhook_ref)
    include_commit = commits.get(include_webhook_ref)
    if webhook_dir is None:
        files = ((path, commit) for path in webhooks)
        captures = list(routing_sources(files, repo, "Alertmanager webhook", webhook_labels))
    else:
        directory = os.fspath(webhook_dir)
        if not directory:
            raise ValueError("--webhook-dir requires a nonempty directory path")
        if commit is None:
            directory = str(Path(directory))
            captures = local_directory_webhooks(directory)
        else:
            directory = directory.removesuffix("/")
            captures, included_files = committed_directory_webhooks(repo, commit, directory, include_commit)
        if not captures:
            raise ValueError(f"webhook directory {directory!r} contains no regular JSON files")

    # Keep the first example of each label set for amtool and retain every original row for the report.
    samples = {}
    for source, alerts in captures:
        for index, labels in enumerate(alerts, 1):
            samples.setdefault(tuple(labels.items()), (labels, f"{source['path']}, alert {index}"))

    def evaluate(info, config, integrations):
        receivers = evaluate_routes(info["path"], config, integrations.keys(), samples.values(), amtool,
                                    include_tool_stderr=include_diagnostics, include_match_counts=True)
        return dict(zip(samples, receivers, strict=True))

    previous = evaluate(before_info, before_config, before_integrations)
    if protected:
        unobserved = protected.difference(name for matched in previous.values() for name in matched)
        if unobserved:
            names = ", ".join(literal(name) for name in sorted(unobserved))
            raise ValueError(f"no captured alert matched the following protected receivers in the baseline: {names}")
    proposed = previous if before_config == after_config else evaluate(after_info, after_config, after_integrations)
    summary = {"alerts": 0, "changed": 0, "removed_from": 0}
    if protected:
        summary["protected_losses"] = 0
    if check_integrations:
        reductions = reduced_integrations(before_integrations, after_integrations)
        summary.update(integration_reductions=0, integration_failures=0)
    if check_duplicates:
        summary["duplicate_match_increases"] = 0
    target_losses = {}
    for gate in target_gates:
        baseline = before_targets[gate]
        target_losses[gate] = lost_webhook_targets(baseline, after_targets[gate]), lost_webhook_targets(baseline, {})
        summary[ROUTING_GATE_COUNTS[gate]] = 0
    if combined:
        summary["failed_alerts"] = 0
    results = []
    for source, alerts in captures:
        rows = []
        for index, labels in enumerate(alerts, 1):
            key = tuple(labels.items())
            before_counts, after_counts = previous[key], proposed[key]
            old_names, new_names = before_counts.keys(), after_counts.keys()
            added, removed = sorted(new_names - old_names), sorted(old_names - new_names)
            changed = old_names != new_names
            row = {"index": index, "labels": labels, "before_receivers": list(old_names), "after_receivers": list(new_names),
                   "added_receivers": added, "removed_receivers": removed, "changed": changed}
            violations = {"any-change": changed, "removal": bool(removed)}
            if protected:
                losses = [name for name in removed if name in protected]
                row["removed_protected_receivers"] = losses
                violations["protected-removal"] = bool(losses)
            if check_integrations:
                losses = [loss for name in old_names if name in new_names for loss in reductions[name]]
                row["integration_reductions"] = losses
                violations["integration-removal"] = bool(removed or losses)
                summary["integration_reductions"] += bool(losses)
            if check_duplicates:
                increases = [{"receiver": name, "before": before_counts.get(name, 0), "after": count}
                             for name, count in after_counts.items() if count > 1 and count > before_counts.get(name, 0)]
                row.update(before_match_counts=before_counts, after_match_counts=after_counts,
                           duplicate_match_increases=increases)
                violations["duplicate-match-increase"] = bool(increases)
            for gate, (retained, unrouted) in target_losses.items():
                losses = []
                for name in old_names:
                    by_name = retained if name in new_names else unrouted
                    if name in by_name:
                        losses.append(by_name[name])
                row[WEBHOOK_LOSS_FIELDS[gate]] = losses
                violations[gate] = bool(losses)
            failed_gates = [gate for gate in gates if violations[gate]]
            if combined:
                row["failed_gates"] = failed_gates
                summary["failed_alerts"] += bool(failed_gates)
            row["passed"] = not failed_gates
            for gate, violation in violations.items():
                summary[ROUTING_GATE_COUNTS[gate]] += violation
            rows.append(row)
        summary["alerts"] += len(rows)
        results.append({**source, "alerts": rows})
    failure_count = summary["failed_alerts" if combined else ROUTING_GATE_COUNTS[gates[0]]]
    report = {"schema_version": 2 if combined else 1, "fail_on": list(gates) if combined else gates[0],
              "passed": failure_count == 0,
              "before": before_info, "after": after_info, "summary": summary, "webhooks": results}
    if protected:
        report["protected_receivers"] = sorted(protected)
    if webhook_dir is not None:
        report["webhook_directory"] = {"path": directory, "files": len(captures)}
        if commit is not None:
            report["webhook_directory"]["commit"] = commit
        if include_commit is not None:
            report["webhook_directory"].update(include_commit=include_commit, included_files=included_files)
    return report


def integration_reduction_text(reduction):
    return (f"{literal(reduction['receiver'])} {reduction['integration']} "
            f"{reduction['before']} → {reduction['after']}")


def match_count_change_text(change):
    return f"{literal(change['receiver'])} {change['before']} → {change['after']}"


def webhook_target_loss_text(loss):
    noun = "target" if loss["removed"] == 1 else "targets"
    return (f"{literal(loss['receiver'])} lost {loss['removed']} baseline webhook {noun} "
            f"({loss['before']} before, {loss['after']} after)")


def resolved_webhook_loss_text(loss):
    noun = "target" if loss["removed"] == 1 else "targets"
    return (f"{literal(loss['receiver'])} lost resolved notifications on {loss['removed']} baseline webhook {noun} "
            f"({loss['before']} enabled before, {loss['after']} enabled after)")


def routing_row_changed(row):
    return (row["changed"] or not row["passed"]
            or row.get("before_match_counts") != row.get("after_match_counts"))


def comparison_markdown(report, *, changed_only=False):
    def source_label(source):
        label = code(source["path"])
        return label + " at " + code(source["commit"]) if "commit" in source else label

    summary = report["summary"]
    verdict = "Passed" if report["passed"] else "Failed"
    noun = "alert" if summary["alerts"] == 1 else "alerts"
    protected = report.get("protected_receivers")
    selected = report["fail_on"]
    combined = isinstance(selected, list)
    gates = selected if combined else [selected]
    check_integrations = "integration-removal" in gates
    check_duplicates = "duplicate-match-increase" in gates
    check_webhook_targets = "webhook-target-removal" in gates
    check_resolved_webhooks = "resolved-webhook-loss" in gates
    if combined:
        gate_verdict = (f"**{verdict}** under {', '.join(code(gate) for gate in gates)}. "
                        f"{summary['failed_alerts']} of {summary['alerts']} {noun} failed at least one gate.")
    else:
        gate_verdict = f"**{verdict}** under the {code(selected)} gate."
    lines = ["## Alertmanager routing comparison", "",
             f"{gate_verdict} "
             f"{summary['changed']} of {summary['alerts']} {noun} changed receivers. "
             f"{summary['removed_from']} lost at least one receiver."]
    if combined:
        lines.extend(["", "| Gate | Failed alerts |", "| --- | --- |"])
        for gate in gates:
            lines.append(f"| {code(gate)} | {summary[ROUTING_GATE_COUNTS[gate]]} |")
    if protected:
        lines.extend(["", f"Protected receivers are {receiver_names(protected)}. "
                          f"{summary['protected_losses']} of {summary['alerts']} {noun} lost a protected receiver."])
    if check_integrations:
        reductions = (f"{summary['integration_reductions']} of {summary['alerts']} {noun} matched a retained receiver "
                      "with fewer integrations of at least one type.")
        if not combined:
            reductions += f" {summary['integration_failures']} failed the gate."
        lines.extend(["", reductions])
    if check_duplicates:
        lines.extend(["", f"{summary['duplicate_match_increases']} of {summary['alerts']} {noun} matched the same receiver "
                          "on more routes than before, with at least two matches in the proposed configuration."])
    if check_webhook_targets:
        lines.extend(["", f"{summary['webhook_target_failures']} of {summary['alerts']} {noun} "
                          "lost at least one baseline webhook target on a matched receiver."])
    if check_resolved_webhooks:
        lines.extend(["", f"{summary['resolved_webhook_failures']} of {summary['alerts']} {noun} "
                          "lost resolved notifications on at least one baseline webhook target."])
    lines.extend(["", "| Config | Source | SHA-256 |", "| --- | --- | --- |"])
    for side in ("before", "after"):
        source = report[side]
        lines.append(f"| {side.title()} | {source_label(source)} | {code(source['sha256'])} |")
    if "webhook_directory" in report:
        directory = report["webhook_directory"]
        if "include_commit" in directory:
            baseline_count = directory["files"] - directory["included_files"]
            lines.extend(["", f"Read {code(directory['path'])} with {baseline_count} baseline "
                          f"and {directory['included_files']} new or edited captures. "
                          f"The baseline is {code(directory['commit'])}. "
                          f"The inclusion revision is {code(directory['include_commit'])}."])
        else:
            noun = "file" if directory["files"] == 1 else "files"
            lines.extend(["", f"Read {directory['files']} webhook {noun} from {source_label(directory)}."])
    if changed_only:
        scope = "The gates and totals" if combined else "The gate and totals"
        lines.extend(["", f"Showing changed alert rows. {scope} cover every captured alert."])
    receiver_columns = {"before_receivers": "Before", "after_receivers": "After",
                        "added_receivers": "Added", "removed_receivers": "Removed"}
    if check_duplicates:
        receiver_columns = {"before_match_counts": "Before (route matches)", "after_match_counts": "After (route matches)",
                            "added_receivers": "Added", "removed_receivers": "Removed"}
    if protected:
        receiver_columns["removed_protected_receivers"] = "Protected receivers lost"
    columns = ["Alert", "Labels", *receiver_columns.values()]
    evidence_columns = {}
    changes = "changed route match counts" if check_duplicates else "changed receivers"
    if check_integrations:
        evidence_columns["integration_reductions"] = ("Integration count reductions", integration_reduction_text)
        changes += " or matched a retained receiver with fewer integrations of a given type"
    if check_duplicates:
        evidence_columns["duplicate_match_increases"] = ("Increased duplicate matches", match_count_change_text)
    if check_webhook_targets:
        evidence_columns["webhook_target_losses"] = ("Webhook targets lost", webhook_target_loss_text)
        changes += " or lost a baseline webhook target"
    if check_resolved_webhooks:
        evidence_columns["resolved_webhook_losses"] = ("Webhooks losing resolved notifications", resolved_webhook_loss_text)
        changes += " or lost resolved notifications on a baseline webhook target"
    columns.extend(title for title, _ in evidence_columns.values())
    columns.append("Result" if combined else "Gate")
    if combined:
        columns.append("Failed gates")
    header = ["", "| " + " | ".join(columns) + " |", "|" + " --- |" * len(columns)]
    for source in report["webhooks"]:
        lines.extend(["", f"### {source_label(source)}", "", f"SHA-256 {code(source['sha256'])}"])
        alerts = source["alerts"]
        if changed_only:
            alerts = [row for row in alerts if routing_row_changed(row)]
            lines.extend(["", f"{len(alerts)}/{len(source['alerts'])} alerts {changes}."])
            if not alerts:
                continue
        lines.extend(header)
        for row in alerts:
            cells = [str(row["index"]), code(literal(row["labels"]))]
            for field in receiver_columns:
                values = row[field]
                if isinstance(values, dict):
                    cells.append(", ".join(code(f"{literal(name)} × {count}") for name, count in values.items()) or "—")
                else:
                    cells.append(receiver_names(values))
            for field, (_, render) in evidence_columns.items():
                cells.append(", ".join(code(render(item)) for item in row[field]) or "—")
            cells.append("Pass" if row["passed"] else "Fail")
            if combined:
                cells.append(", ".join(code(gate) for gate in row["failed_gates"]) or "—")
            lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def junit_json(value, *, indent=None):
    # Preserve names in their original language. XML 1.0 excludes a few code
    # points JSON can carry literally, so escape just those inside JSON strings.
    document = json.dumps(value, indent=indent, ensure_ascii=False)
    return XML_INVALID.sub(lambda match: f"\\u{ord(match[0]):04x}", document)


def routing_failure_message(row, gate):
    if gate == "protected-removal":
        return f"Lost protected receivers: {literal(row['removed_protected_receivers'])}"
    if gate == "removal":
        return f"Lost receivers: {literal(row['removed_receivers'])}"
    if gate == "integration-removal":
        reasons = []
        if row["removed_receivers"]:
            reasons.append(f"Lost receivers {literal(row['removed_receivers'])}")
        if row["integration_reductions"]:
            detail = ", ".join(integration_reduction_text(item) for item in row["integration_reductions"])
            reasons.append(f"Reduced integration counts for {detail}")
        return ". ".join(reasons)
    if gate == "duplicate-match-increase":
        changes = ", ".join(match_count_change_text(item) for item in row["duplicate_match_increases"])
        return f"Increased duplicate route matches for {changes}"
    if gate == "webhook-target-removal":
        return ", ".join(webhook_target_loss_text(item) for item in row["webhook_target_losses"])
    if gate == "resolved-webhook-loss":
        return ", ".join(resolved_webhook_loss_text(item) for item in row["resolved_webhook_losses"])
    return f"Added {literal(row['added_receivers'])}, removed {literal(row['removed_receivers'])}"


def comparison_junit(report):
    selected = report["fail_on"]
    combined = isinstance(selected, list)
    failure_count = "failed_alerts" if combined else ROUTING_GATE_COUNTS[selected]
    counts = {"tests": str(report["summary"]["alerts"]), "errors": "0", "skipped": "0",
              "failures": str(report["summary"][failure_count])}
    root = ElementTree.Element("testsuites", name="Alertmanager routing comparison", **counts)
    replays = Counter()
    for webhook in report["webhooks"]:
        path = XML_INVALID.sub("\ufffd", webhook["path"])
        # GitLab and Jenkins identify tests by classname and name. Keep repeated
        # captures distinct even when two filesystem paths sanitize to the same text.
        replays[path] += 1
        alerts = webhook["alerts"]
        suite = ElementTree.SubElement(root, "testsuite", name=path, tests=str(len(alerts)), errors="0", skipped="0",
                                       failures=str(sum(not row["passed"] for row in alerts)))
        properties = ElementTree.SubElement(suite, "properties")
        values = {"fail_on": junit_json(selected) if combined else selected}
        for role, source in (("before", report["before"]), ("after", report["after"]), ("webhook", webhook)):
            for key in ("path", "sha256", "commit"):
                if key in source:
                    values[f"{role}.{key}"] = source[key]
        if "protected_receivers" in report:
            values["protected_receivers"] = junit_json(report["protected_receivers"])
        for name, value in values.items():
            ElementTree.SubElement(properties, "property", name=name, value=XML_INVALID.sub("\ufffd", value))

        for row in alerts:
            title = f"Alert {row['index']}"
            if replays[path] > 1:
                title += f" (replay {replays[path]})"
            if row["labels"].get("alertname"):
                title += ": " + row["labels"]["alertname"]
            case = ElementTree.SubElement(suite, "testcase", classname=path, name=XML_INVALID.sub("\ufffd", title))
            if not routing_row_changed(row):
                continue
            if row["passed"]:
                evidence = ElementTree.SubElement(case, "system-out")
            else:
                if combined:
                    message = " | ".join(f"{gate}: {routing_failure_message(row, gate)}" for gate in row["failed_gates"])
                    failure_type = "routing-gates"
                else:
                    message = routing_failure_message(row, selected)
                    failure_type = selected
                evidence = ElementTree.SubElement(case, "failure", type=failure_type, message=XML_INVALID.sub("\ufffd", message))
            evidence.text = junit_json(row, indent=2)
    return serialize_junit(root)


def add_routing_options(parser, *, formats=("markdown", "json")):
    parser.add_argument("--amtool", default=os.environ.get("AMTOOL") or "amtool", metavar="PATH",
                        help="Alertmanager amtool executable (default: AMTOOL or amtool on PATH)")
    parser.add_argument("--format", choices=formats, default="markdown", help="report format (default: markdown)")


def write_routing_stdout(document):
    # Close our own buffer inside the CLI's error handler, including for short reports.
    # Leaving a failed flush to interpreter shutdown can replace the routing exit status.
    if isinstance(document, str):
        try:
            descriptor = sys.stdout.fileno()
        except (AttributeError, UnsupportedOperation):
            # A caller may have redirected stdout to an in-memory text stream.
            sys.stdout.write(document)
            sys.stdout.flush()
            return
        destination = open(descriptor, "w", encoding=sys.stdout.encoding, errors=sys.stdout.errors, closefd=False)
    else:
        destination = open(sys.stdout.fileno(), "wb", closefd=False)
    with destination:
        destination.write(document)


def compare_routing_main(argv) -> int:
    parser = argparse.ArgumentParser(prog="incident-to-promtool compare-routing",
                                     description="Compare Alertmanager receiver changes across captured webhooks.")
    parser.add_argument("webhooks", nargs="*", metavar="WEBHOOK.json", help="captured webhook JSON (one or more)")
    parser.add_argument("--webhook-dir", metavar="DIR",
                        help="recursively select regular .json files, case-insensitive; skip symlinks and .git directories")
    parser.add_argument("--before", required=True, metavar="FILE", help="baseline Alertmanager config")
    parser.add_argument("--after", required=True, metavar="FILE", help="proposed Alertmanager config")
    parser.add_argument("--fail-on", choices=tuple(ROUTING_GATE_COUNTS), action="append",
                        help="fail when any selected gate fails; repeat to check multiple gates (default: any-change)")
    parser.add_argument("--protect-receiver", action="append", default=[], metavar="NAME",
                        help="receiver to retain for every alert it matched in the baseline (repeat with --fail-on protected-removal)")
    parser.add_argument("--changed-only", action="store_true", help="show only changed alert rows in the Markdown report")
    parser.add_argument("--before-ref", metavar="REF", help="read --before from this local Git revision")
    parser.add_argument("--after-ref", metavar="REF", help="read --after from this local Git revision")
    parser.add_argument("--webhook-ref", metavar="REF", help="read webhook inputs from this local Git revision")
    parser.add_argument("--include-webhook-ref", metavar="REF",
                        help="also replay new or edited captures from this revision (requires --webhook-dir and --webhook-ref)")
    parser.add_argument("--repo", type=Path, default=Path("."), metavar="DIR",
                        help="repository for Git inputs, whose paths are relative to its root (default: current directory)")
    parser.add_argument("--junit-report", type=Path, metavar="FILE",
                        help="write a new JUnit XML file for all alerts, including on a failed gate")
    add_routing_options(parser, formats=("markdown", "json", "junit"))
    args = parser.parse_args(argv)
    if args.changed_only and args.format != "markdown":
        parser.error("--changed-only requires Markdown output")
    try:
        report = compare_routing(args.webhooks, args.before, args.after, args.fail_on or "any-change", args.amtool,
                                 repo=args.repo, before_ref=args.before_ref, after_ref=args.after_ref,
                                 webhook_ref=args.webhook_ref, webhook_dir=args.webhook_dir,
                                 include_webhook_ref=args.include_webhook_ref, protected_receivers=args.protect_receiver)
        if args.format == "junit" or args.junit_report is not None:
            document = comparison_junit(report)
            if args.junit_report is not None:
                write_reports(report, None, args.junit_report, document)
        if args.format == "json":
            # POSIX paths may contain surrogate-escaped bytes. Preserve them as JSON escapes.
            text = json.dumps(report, ensure_ascii=False, indent=2)
            document = text.encode("utf-8", "backslashreplace").decode("utf-8") + "\n"
        elif args.format == "markdown":
            document = comparison_markdown(report, changed_only=args.changed_only) + "\n"
        write_routing_stdout(document)
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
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
        document = json.dumps(report, ensure_ascii=False, indent=2) if args.format == "json" else routing_markdown(report)
        write_routing_stdout(document + "\n")
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0 if report["passed"] else 1
