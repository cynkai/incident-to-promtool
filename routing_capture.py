"""Prepare a labels-only Alertmanager capture for routing replay."""

import argparse
import os
from pathlib import Path
import sys

from alertmanager_routing import declared_receivers, evaluate_routes, literal, read_input, utf8_string, webhook_labels
from incident_to_promtool import json_document, write_new_json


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

    for path in dict.fromkeys(configs):
        config = read_input(path)
        declared = declared_receivers(config, path)
        evaluated = evaluate_routes(path, config, declared, samples.values(), amtool,
                                    include_tool_stderr=False, include_match_counts=verify_match_counts)
        receivers = dict(zip(samples, evaluated, strict=True))
        for index, (before, after) in enumerate(zip(original, prepared, strict=True), 1):
            previous = receivers[tuple(before.items())]
            current = receivers[tuple(after.items())]
            if previous != current:
                measured = "receiver match counts" if verify_match_counts else "receiver set"
                return (f"{path}, alert {index}: {measured} changed from {literal(previous)} "
                        f"to {literal(current)} after label selection")
    return None


def prepare_routing_capture_main(argv) -> int:
    parser = argparse.ArgumentParser(prog="incident-to-promtool prepare-routing-capture",
                                     description="Extract alert labels from a captured Alertmanager webhook for routing replay.")
    parser.add_argument("webhook", metavar="WEBHOOK", help="captured webhook JSON file, or - to read standard input")
    parser.add_argument("--output", type=Path, metavar="FILE", help="write a new capture file (default: standard output)")
    parser.add_argument("--keep-label", action="append", default=[], metavar="NAME",
                        help="keep this exact label name when present (repeatable; default: keep every label)")
    parser.add_argument("--verify-config", type=Path, action="append", default=[], metavar="FILE",
                        help="check every alert keeps its receivers under this Alertmanager config (repeatable)")
    parser.add_argument("--verify-match-counts", action="store_true",
                        help="with --verify-config, require the same number of route matches per receiver for every alert")
    parser.add_argument("--amtool", default=os.environ.get("AMTOOL") or "amtool", metavar="PATH",
                        help="amtool executable for --verify-config (default: AMTOOL or amtool on PATH)")
    args = parser.parse_args(argv)
    if args.verify_match_counts and not args.verify_config:
        parser.error("--verify-match-counts requires --verify-config")
    try:
        contents = sys.stdin.buffer.read() if args.webhook == "-" else None
        original = webhook_labels(args.webhook, contents)
        prepared = select_labels(original, args.keep_label)
        if args.verify_config:
            mismatch = receiver_mismatch(original, prepared, args.verify_config, args.amtool,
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
