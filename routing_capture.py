"""Prepare a labels-only Alertmanager capture for routing replay."""

import argparse
import os
from pathlib import Path
import re
import sys

from alertmanager_routing import (
    alert_labels, declared_receivers, evaluate_routes, literal, read_input, read_routing_json,
    read_webhook, receiver_name, utf8_string, write_routing_stdout,
)
from incident_to_promtool import json_document, read_committed_file, resolve_commit, write_new_json


def grafana_webhook_labels(path, contents):
    payload = read_routing_json(path, contents, "Grafana webhook")
    if not isinstance(payload, dict) or payload.get("version") != "1":
        raise ValueError(f"{path}: expected a default Grafana webhook object with version '1'")
    # The default contact-point payload includes the count even when all alerts fit.
    truncated = payload.get("truncatedAlerts")
    if type(truncated) is not int or truncated != 0:
        raise ValueError(f"{path}: Grafana truncatedAlerts must be the integer 0 to check every alert")
    return alert_labels(path, payload.get("alerts"))


def api_receiver_sets(path, alerts):
    recorded = []
    for index, alert in enumerate(alerts, 1):
        location = f"{path}: alert {index}"
        receivers = alert.get("receivers")
        if not isinstance(receivers, list) or not receivers:
            raise ValueError(f"{location}: --verify-api-receivers requires a nonempty receivers array")
        names = set()
        for number, receiver in enumerate(receivers, 1):
            name = receiver.get("name") if isinstance(receiver, dict) else None
            names.add(receiver_name(name, f"{location} receiver {number} name"))
        recorded.append(sorted(names))
    return recorded


class ReceiverMismatch(ValueError):
    """A completed routing check found a difference."""


# Alertmanager template.Data applies Go regexp.QuoteMeta to the webhook receiver.
WEBHOOK_QUOTE_META = str.maketrans({c: "\\" + c for c in r"\.+*?()|[]{}^$"})


def recorded_webhook_receiver(path, value):
    if not isinstance(value, str) or not value:
        raise ValueError(f"{path}: webhook receiver verification requires a nonempty receiver string")
    wire = receiver_name(value, f"{path}: webhook receiver")
    raw = re.sub(r"\\(.)", r"\1", wire)
    if raw.translate(WEBHOOK_QUOTE_META) != wire:
        raise ValueError(f"{path}: invalid escaping in the native Alertmanager webhook receiver field")
    return raw


class CaptureRoutes:
    """Native routing decisions for one immutable verification configuration."""

    def __init__(self, path, contents, original, recorded, amtool, match_counts):
        self.path = path
        self.contents = contents
        self.declared = declared_receivers(contents, path, include_parser_detail=False)
        self.amtool = amtool
        self.match_counts = match_counts
        self.baseline = {}
        self.expected = self.evaluate(original, self.baseline)
        if isinstance(recorded, str):
            # A delivery identifies its one receiver; continue routes can match others.
            for index, actual in enumerate(self.expected, 1):
                if recorded not in actual:
                    raise ReceiverMismatch(f"{path}, alert {index}: webhook recorded receiver {literal(recorded)}, "
                                           f"but the original labels matched {literal(sorted(actual))} in this configuration")
        elif recorded is not None:
            for index, (actual, names) in enumerate(zip(self.expected, recorded, strict=True), 1):
                if sorted(actual) != names:
                    raise ReceiverMismatch(f"{path}, alert {index}: API recorded receivers {literal(names)}, "
                                           f"but the original labels matched {literal(sorted(actual))} in this configuration")

    def evaluate(self, rows, known):
        samples = {}
        for index, labels in enumerate(rows, 1):
            if labels not in known and labels not in samples:
                samples[labels] = (dict(labels), f"alert {index}")
        if samples:
            evaluated = evaluate_routes(self.path, self.contents, self.declared, samples.values(), self.amtool,
                                        include_tool_stderr=False, include_match_counts=self.match_counts)
            known.update(zip(samples, evaluated, strict=True))
        return [known[labels] for labels in rows]

    def mismatch(self, trial, accepted):
        # The last accepted projection has the same decisions as the original rows.
        # Reuse both, without retaining every intermediate combination of label values.
        known = self.baseline.copy()
        known.update(zip(accepted, self.expected, strict=True))
        results = self.evaluate(trial, known)
        for index, (previous, current) in enumerate(zip(self.expected, results, strict=True), 1):
            if previous != current:
                measured = "receiver match counts" if self.match_counts else "receiver set"
                return (f"{self.path}, alert {index}: {measured} changed from {literal(previous)} "
                        f"to {literal(current)} after label selection")
        return None


def verification_routes(configs, repo, original, amtool, match_counts):
    for (path, commit), recorded in configs.items():
        if commit is None:
            contents = read_input(path)
        else:
            contents = read_committed_file(repo, commit, path, "Alertmanager config")
            path = f"{path} at {commit}"
        yield CaptureRoutes(path, contents, original, recorded, amtool, match_counts)


def prepare_labels(alerts, keep_labels, configs, amtool, *, repo, minimize, verify_match_counts):
    if not configs and not keep_labels:
        return alerts
    names = {name for labels in alerts for name in labels}
    keep = {utf8_string(name, "--keep-label") for name in keep_labels}
    if "" in keep:
        raise ValueError("--keep-label requires a nonempty label name")
    missing = keep - names
    if missing:
        raise ValueError(f"--keep-label names absent from every alert: {literal(sorted(missing))}")
    if minimize:
        keep.add("alertname")
    elif not keep:
        keep = names

    if not configs:
        return [{name: value for name, value in labels.items() if name in keep} for labels in alerts]
    original = [tuple(labels.items()) for labels in alerts]
    pinned = [tuple(item for item in row if item[0] in keep) for row in original]
    routes = verification_routes(configs, repo, original, amtool, minimize or verify_match_counts)
    if not minimize:
        for config in routes:
            if difference := config.mismatch(pinned, original):
                raise ReceiverMismatch(difference)
        return [dict(row) for row in pinned]

    minimized = minimize_labels(original, pinned, names - keep, list(routes))
    return [dict(row) for row in minimized]


def minimize_labels(original, pinned, remaining, routes):
    """Drop blocks of label names until another pass preserves no further deletion."""
    if not any(config.mismatch(pinned, original) for config in routes):
        return pinned
    accepted = original
    while len(remaining) > 1:
        start = sorted(remaining)
        groups = [start]
        while groups:
            group = groups.pop()
            # Removing every remaining name would repeat the failed pins-only trial.
            if len(group) < len(remaining):
                dropped = set(group)
                trial = [tuple(item for item in row if item[0] not in dropped) for row in accepted]
                if not any(config.mismatch(trial, accepted) for config in routes):
                    accepted = trial
                    remaining.difference_update(dropped)
                    continue
            if len(group) > 1:
                middle = len(group) // 2
                groups.extend((group[middle:], group[:middle]))
        # Removing a later label can make a formerly required label removable.
        if len(remaining) == len(start):
            break
    return accepted


def prepare_routing_capture_main(argv) -> int:
    parser = argparse.ArgumentParser(prog="incident-to-promtool prepare-routing-capture",
                                     description="Prepare a routing fixture from an Alertmanager webhook, API alert list or Grafana webhook.")
    parser.add_argument("source", metavar="INPUT", help="capture JSON file, or - to read standard input")
    parser.add_argument("--input-format", choices=("webhook", "alertmanager-api", "grafana-webhook"), default="webhook",
                        help="an Alertmanager webhook (default), Alertmanager GET /api/v2/alerts JSON array, "
                             "or Grafana default version 1 webhook")
    parser.add_argument("--output", type=Path, metavar="FILE", help="write a new capture file (default: standard output)")
    parser.add_argument("--keep-label", action="append", default=[], metavar="NAME",
                        help="keep this name when present (repeatable). With --minimize-labels it is pinned alongside alertname")
    parser.add_argument("--minimize-labels", action="store_true",
                        help="drop label names while preserving per-receiver match counts in every verification config")
    parser.add_argument("--verify-config", type=Path, action="append", default=[], metavar="FILE",
                        help="check every alert keeps its receivers under this Alertmanager config (repeatable)")
    parser.add_argument("--verify-api-receivers", type=Path, action="append", default=[], metavar="FILE",
                        help="also require this config to match the receiver names recorded on every API alert (repeatable)")
    parser.add_argument("--verify-webhook-receiver", type=Path, action="append", default=[], metavar="FILE",
                        help="also require every original alert to match the native webhook's recorded receiver in this config (repeatable)")
    parser.add_argument("--verify-webhook-receiver-at", nargs=2, action="append", default=[], metavar=("REF", "FILE"),
                        help="verify the webhook receiver using a repository-root-relative config at a local Git revision (repeatable)")
    parser.add_argument("--repo", type=Path, default=Path("."), metavar="DIR",
                        help="Git repository used for --verify-webhook-receiver-at (default: current directory)")
    parser.add_argument("--verify-match-counts", action="store_true",
                        help="require label selection to preserve route match counts in every verification config")
    parser.add_argument("--amtool", default=os.environ.get("AMTOOL") or "amtool", metavar="PATH",
                        help="amtool executable for verification (default: AMTOOL or amtool on PATH)")
    args = parser.parse_args(argv)
    if args.verify_api_receivers and args.input_format != "alertmanager-api":
        parser.error("--verify-api-receivers requires --input-format alertmanager-api")
    verify_delivery = args.verify_webhook_receiver or args.verify_webhook_receiver_at
    if verify_delivery and args.input_format != "webhook":
        option = "--verify-webhook-receiver" if args.verify_webhook_receiver else "--verify-webhook-receiver-at"
        parser.error(f"{option} requires --input-format webhook")
    if not (args.verify_config or args.verify_api_receivers or verify_delivery):
        if args.verify_match_counts:
            parser.error("--verify-match-counts requires --verify-config, --verify-api-receivers, --verify-webhook-receiver or --verify-webhook-receiver-at")
        if args.minimize_labels:
            parser.error("--minimize-labels requires --verify-config, --verify-api-receivers, --verify-webhook-receiver or --verify-webhook-receiver-at")
    try:
        contents = sys.stdin.buffer.read() if args.source == "-" else None
        recorded = None
        recorded_paths = ()
        if args.input_format == "alertmanager-api":
            alerts = read_routing_json(args.source, contents, "Alertmanager API alert list")
            original = alert_labels(args.source, alerts)
            if args.verify_api_receivers:
                recorded = api_receiver_sets(args.source, alerts)
                recorded_paths = args.verify_api_receivers
        elif args.input_format == "grafana-webhook":
            original = grafana_webhook_labels(args.source, contents)
        else:
            original, receiver = read_webhook(args.source, contents)
            if verify_delivery:
                recorded = recorded_webhook_receiver(args.source, receiver)
                recorded_paths = args.verify_webhook_receiver
        configs = {(path, None): recorded for path in recorded_paths}
        commits = {}
        for ref, path in args.verify_webhook_receiver_at:
            if ref not in commits:
                commits[ref] = resolve_commit(args.repo, ref)
            configs[path, commits[ref]] = recorded
        for path in args.verify_config:
            configs.setdefault((path, None), None)
        prepared = prepare_labels(original, args.keep_label, configs, args.amtool, repo=args.repo,
                                  minimize=args.minimize_labels, verify_match_counts=args.verify_match_counts)
        capture = {"version": "4", "alerts": [{"labels": labels} for labels in prepared]}
        if args.output is None:
            write_routing_stdout(json_document(capture))
        else:
            write_new_json(args.output, capture)
    except ReceiverMismatch as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except FileExistsError:
        print(f"error: output file already exists: {args.output}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0
