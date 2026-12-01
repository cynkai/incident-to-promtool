"""Prepare a labels-only Alertmanager capture for routing replay."""

import argparse
import os
from pathlib import Path
import sys

from alertmanager_routing import (
    alert_labels, declared_receivers, evaluate_routes, literal, read_input, read_routing_json,
    receiver_name, utf8_string, webhook_labels,
)
from incident_to_promtool import json_document, write_new_json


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


def select_labels(alerts, keep_labels):
    if not keep_labels:
        return alerts
    keep = {utf8_string(name, "--keep-label") for name in keep_labels}
    if "" in keep:
        raise ValueError("--keep-label requires a nonempty label name")
    missing = keep.difference(name for labels in alerts for name in labels)
    if missing:
        raise ValueError(f"--keep-label names absent from every alert: {literal(sorted(missing))}")
    return [{name: value for name, value in labels.items() if name in keep} for labels in alerts]


def receiver_mismatch(original, prepared, configs, amtool, *, verify_match_counts=False):
    # Evaluate each distinct label set once per config, including sets shared by both forms.
    samples = {}
    for index, pair in enumerate(zip(original, prepared, strict=True), 1):
        for labels in pair:
            samples.setdefault(tuple(labels.items()), (labels, f"alert {index}"))

    for path, recorded in configs.items():
        config = read_input(path)
        declared = declared_receivers(config, path, include_parser_detail=False)
        evaluated = evaluate_routes(path, config, declared, samples.values(), amtool,
                                    include_tool_stderr=False, include_match_counts=verify_match_counts)
        receivers = dict(zip(samples, evaluated, strict=True))
        for index, (before, after) in enumerate(zip(original, prepared, strict=True), 1):
            previous = receivers[tuple(before.items())]
            current = receivers[tuple(after.items())]
            if recorded is not None and sorted(previous) != recorded[index - 1]:
                return (f"{path}, alert {index}: API recorded receivers {literal(recorded[index - 1])}, "
                        f"but the original labels matched {literal(sorted(previous))} in this configuration")
            if previous != current:
                measured = "receiver match counts" if verify_match_counts else "receiver set"
                return (f"{path}, alert {index}: {measured} changed from {literal(previous)} "
                        f"to {literal(current)} after label selection")
    return None


def prepare_routing_capture_main(argv) -> int:
    parser = argparse.ArgumentParser(prog="incident-to-promtool prepare-routing-capture",
                                     description="Prepare a routing fixture from an Alertmanager webhook or API alert list.")
    parser.add_argument("source", metavar="INPUT", help="capture JSON file, or - to read standard input")
    parser.add_argument("--input-format", choices=("webhook", "alertmanager-api"), default="webhook",
                        help="input shape: a webhook (default) or the JSON array from Alertmanager GET /api/v2/alerts")
    parser.add_argument("--output", type=Path, metavar="FILE", help="write a new capture file (default: standard output)")
    parser.add_argument("--keep-label", action="append", default=[], metavar="NAME",
                        help="keep this exact label name when present (repeatable; default: keep every label)")
    parser.add_argument("--verify-config", type=Path, action="append", default=[], metavar="FILE",
                        help="check every alert keeps its receivers under this Alertmanager config (repeatable)")
    parser.add_argument("--verify-api-receivers", type=Path, action="append", default=[], metavar="FILE",
                        help="also require this config to match the receiver names recorded on every API alert (repeatable)")
    parser.add_argument("--verify-match-counts", action="store_true",
                        help="require label selection to preserve route match counts in every verification config")
    parser.add_argument("--amtool", default=os.environ.get("AMTOOL") or "amtool", metavar="PATH",
                        help="amtool executable for verification (default: AMTOOL or amtool on PATH)")
    args = parser.parse_args(argv)
    if args.verify_api_receivers and args.input_format != "alertmanager-api":
        parser.error("--verify-api-receivers requires --input-format alertmanager-api")
    if args.verify_match_counts and not (args.verify_config or args.verify_api_receivers):
        parser.error("--verify-match-counts requires --verify-config or --verify-api-receivers")
    try:
        contents = sys.stdin.buffer.read() if args.source == "-" else None
        configs = {}
        if args.input_format == "alertmanager-api":
            alerts = read_routing_json(args.source, contents, "Alertmanager API alert list")
            original = alert_labels(args.source, alerts)
            if args.verify_api_receivers:
                recorded = api_receiver_sets(args.source, alerts)
                configs = dict.fromkeys(args.verify_api_receivers, recorded)
        else:
            original = webhook_labels(args.source, contents)
        for path in args.verify_config:
            configs.setdefault(path, None)
        prepared = select_labels(original, args.keep_label)
        if configs:
            mismatch = receiver_mismatch(original, prepared, configs, args.amtool,
                                         verify_match_counts=args.verify_match_counts)
            if mismatch:
                print(f"error: {mismatch}", file=sys.stderr)
                return 1
        capture = {"version": "4", "alerts": [{"labels": labels} for labels in prepared]}
        if args.output is None:
            # Close our own buffer so a failed pipe or full disk is reported exactly once.
            with open(sys.stdout.fileno(), "wb", closefd=False) as destination:
                destination.write(json_document(capture))
        else:
            write_new_json(args.output, capture)
    except FileExistsError:
        print(f"error: output file already exists: {args.output}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0
