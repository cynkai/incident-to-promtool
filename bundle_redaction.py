"""Inventory and pseudonymize selected labels in self-contained incident bundles."""

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import DecimalException
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import shutil
import sys
from tempfile import TemporaryDirectory

import incident_to_promtool as core


RESERVED = {"__name__", "alertname"}


class Refused(Exception):
    """A user-facing reason that never includes bundle contents or promtool output."""


class ToolError(Exception):
    """Describe the failed stage without repeating potentially private diagnostics."""


def capture_options(options):
    # Never pass archived argv to a CLI parser. Only the capture grid and
    # coverage settings emitted by write_prepared_bundle are meaningful here.
    if not isinstance(options, list) or not all(isinstance(item, str) for item in options):
        raise ValueError("invalid generation options")
    args = argparse.Namespace(config=Path(core.BUNDLE_CONFIG), round_up=False, max_shift=None,
                              max_gap=None, required_metrics=[])
    tokens = iter(options)
    for flag in tokens:
        if flag == "--round-up" and not args.round_up:
            args.round_up = True
        elif flag == "--max-shift" and args.max_shift is None:
            args.max_shift = next(tokens, "")
        elif flag == "--max-gap" and args.max_gap is None:
            args.max_gap = next(tokens, "")
        elif flag == "--require-metric":
            args.required_metrics.append(next(tokens, ""))
        else:
            raise ValueError("unsupported generation option")
    return args


@dataclass
class Bundle:
    config: dict
    matrix: dict
    fixture: core.ReplayFixture
    rules: list[bytes]
    summary: dict
    options: argparse.Namespace

    def prepare(self):
        def load_samples(args, config, end, begin_ms, end_ms, *, allow_empty):
            return core.capture_samples(
                [self.matrix], begin_ms, end_ms, allow_empty=allow_empty,
                allow_nonfinite=core.allow_nonfinite_samples(config),
            )

        return core.prepare_capture(self.options, self.config, self.fixture.data["rule_files"],
                                    sample_loader=load_samples)

    def alerts(self):
        for case in self.config["expectations"]:
            yield from case["alerts"]

    def label_sets(self):
        for series in self.matrix["data"]["result"]:
            yield "input_series", series["metric"]
        for alert in self.alerts():
            yield "expected_alerts", alert["labels"]
        yield "external", self.config.get("external_labels", {})


def load_bundle(path):
    with core.open_bundle_archive(path) as (archive, names):
        manifest = core.read_bundle_manifest(archive, path, names)
        if manifest is None:
            raise ValueError("missing manifest")
        fixture, rules, paths = core.read_bundle_fixture(archive, path, manifest, include_archived_rules=True)
        if paths != core.bundled_rule_paths(len(manifest) - len(core.BUNDLE_FIXED_FILES)):
            raise ValueError("expected all bundled rules in order")
        summary = core.read_bundle_json(archive, path, core.BUNDLE_CAPTURE_SUMMARY, manifest)
        config = core.read_bundle_json(archive, path, core.BUNDLE_CONFIG, manifest)
        matrix = core.read_bundle_json(archive, path, core.BUNDLE_MATRIX, manifest)
        with archive.open(core.bundle_member_info(archive, path, "coverage.json")) as content:
            core.verify_bundle_member_hash(path, "coverage.json", core.stream_sha256(content), manifest)

    # Prepare exclusively from inline data. In particular, rule_test_cases
    # must never import a webhook path supplied by an archive.
    if any("alertmanager_webhook" in case or "alerts" not in case for case in config["expectations"]):
        raise ValueError("expected inline alert checkpoints")
    bundle = Bundle(config, matrix, fixture, rules, summary, capture_options(summary["generation_options"]))
    original = bundle.prepare()
    if original.fixture != fixture.data or core.offline_incident_config(original, config) != config:
        raise ValueError("capture and fixture disagree")
    rows = matrix["data"]["result"]
    if len(rows) != len(original.samples) or sum(len(row["values"]) for row in rows) != original.summary["sample_count"]:
        raise ValueError("unexpected series or samples outside the fixture")
    return bundle


def inventory(bundle):
    counts = defaultdict(Counter)
    values = defaultdict(set)
    for field, labels in bundle.label_sets():
        for name, value in labels.items():
            if name not in RESERVED:
                counts[name][field] += 1
                if value:
                    values[name].add(value)
    return {
        "schema_version": 1,
        "labels": [
            {"name": name, "input_series": row["input_series"], "expected_alerts": row["expected_alerts"],
             "external": bool(row["external"]), "distinct_values": len(values[name])}
            for name, row in sorted(counts.items())
        ],
        "rule_files": len(bundle.rules),
        "annotations": sum(len(alert["annotations"]) for alert in bundle.alerts()),
        "external_url": bool(bundle.config.get("external_url")),
    }


def replace_labels(bundle, names):
    """Change structured fields and literal annotation references, never rule text."""
    selected = set()
    occupied = set()
    for _, labels in bundle.label_sets():
        for name, value in labels.items():
            if value:
                occupied.add(value)
                if name in names:
                    selected.add(value)

    # Longest first so a prefix cannot leave the rest of an identifier behind.
    literals = re.compile("|".join(re.escape(value) for value in sorted(selected, key=lambda v: (-len(v), v))))
    shortest = min(map(len, selected))

    # Repeated keys and shared label values are common in large captures.
    # Avoid comparing every one of them against the entire alternation.
    @lru_cache(maxsize=4096)
    def matches(text):
        if len(text) <= shortest:
            return text in selected
        return literals.search(text) is not None

    if any(matches(rule.decode("utf-8")) for rule in bundle.rules):
        raise Refused("A selected value occurs in a rule file. Review the rules before sharing.")
    if matches(bundle.config.get("external_url", "")):
        raise Refused("A selected value occurs in the external URL.")
    aliases = {}
    number = 0
    for value in sorted(selected):
        number += 1
        while f"masked-{number:04d}" in occupied:
            number += 1
        aliases[value] = f"masked-{number:04d}"

    for _, labels in bundle.label_sets():
        for name, value in labels.items():
            if name in names and value:
                labels[name] = aliases[value]
            elif matches(value):
                raise Refused("A selected value occurs in another label. Review the other labels or select both.")
    for alert in bundle.alerts():
        annotations = alert["annotations"]
        for name, text in annotations.items():
            annotations[name] = literals.sub(lambda match: aliases[match[0]], text)
    return len(aliases), matches


def contains_literal(value, matches):
    if isinstance(value, dict):
        return any(matches(key) or contains_literal(item, matches) for key, item in value.items())
    if isinstance(value, list):
        return any(contains_literal(item, matches) for item in value)
    return isinstance(value, str) and matches(value)


def check_replay(stage, run):
    try:
        replay = run()
    except (OSError, ValueError, TypeError):
        raise ToolError(f"Could not run the {stage} replay. Check promtool and the archived rules.") from None
    if not replay["passed"]:
        raise Refused(f"The {stage} replay matched {replay['matched']}/{replay['total']} checkpoints. "
                      "No bundle was written.")
    return replay


def redact(bundle, report, args):
    names = set(args.label)
    rows = [row for row in report["labels"] if row["name"] in names]
    if len(rows) != len(names) or any(not row["distinct_values"] for row in rows):
        raise Refused("Each selected label must have a nonempty value. Check --list-labels.")
    replacements, matches = replace_labels(bundle, names)
    prepared = bundle.prepare()
    if "recording" in bundle.summary:
        prepared.summary["recording"] = bundle.summary["recording"]
    prepared.summary["redaction"] = {"labels": sorted(names), "replacements": replacements}
    # Check decoded strings, including labels whose JSON or PromQL forms
    # would hide quotes and backslashes. Numeric samples are never rewritten.
    if (contains_literal(bundle.config, matches)
            or contains_literal(prepared.summary, matches)
            or contains_literal(bundle.summary["generation_options"], matches)
            or any(contains_literal(row.labels, matches) for row in prepared.samples.values())):
        raise Refused("A selected value still occurs in the capture metadata, labels or annotations.")

    try:
        promtool = core.require_promtool(args.promtool if args.promtool is not None else "promtool")
    except ValueError:
        raise ToolError("Could not find promtool. Install it on PATH or pass --promtool PATH.") from None
    # The archived fixture and the newly prepared data come from separate
    # parses. Never learn new expectations from the transformed samples.
    check_replay("original", lambda: core.replay_archived_rules(promtool, bundle.fixture, bundle.rules))
    with TemporaryDirectory(prefix="incident-redaction-") as temporary:
        candidate = Path(temporary) / "masked.zip"
        core.write_prepared_bundle(bundle.options, candidate, bundle.config, prepared, bundle.rules)
        replay = check_replay("masked", lambda: core.verify_bundle(candidate, promtool=promtool)["replay"])
        with candidate.open("rb") as source:
            checksum = core.stream_sha256(source)
            source.seek(0)
            with core.new_output_file(args.output, "wb") as target:
                shutil.copyfileobj(source, target)
    return {"schema_version": 1, "labels": rows, "replacements": replacements, "sha256": checksum, "replay": replay}


def print_report(report):
    if "replay" in report:
        names = ", ".join(json.dumps(row["name"], ensure_ascii=False) for row in report["labels"])
        count = report["replacements"]
        print(f"Masked {count} distinct {'value' if count == 1 else 'values'} in {names}.")
        total = report["replay"]["total"]
        print(f"Original and masked replays both matched {total}/{total} checkpoints.")
        print(f"ZIP SHA-256 {report['sha256']}")
    else:
        print("Label                Input series   Expected alerts   External   Distinct nonempty values")
        for row in report["labels"]:
            name = json.dumps(row["name"], ensure_ascii=False)
            print(f"{name:<20} {row['input_series']:>12}   {row['expected_alerts']:>15}   "
                  f"{'yes' if row['external'] else 'no':>8}   {row['distinct_values']:>24}")
        url = "present" if report["external_url"] else "absent"
        print(f"Rule files   {report['rule_files']}    Expected annotations   {report['annotations']}    External URL   {url}")
    print("Review full rules, samples, remaining labels, URLs and annotations before sharing.")


def redact_bundle_main(argv):
    parser = argparse.ArgumentParser(
        prog=f"{Path(sys.argv[0]).name} redact-bundle",
        description="List label names or replace selected values and check both replays offline.",
        epilog="Aliases are deterministic. Check unchanged rule files and other data before sharing.",
    )
    parser.add_argument("bundle", type=Path, help="trusted incident ZIP with a manifest")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--list-labels", action="store_true", help="show counts without values or promtool")
    mode.add_argument("--label", action="append", metavar="NAME", help="label to mask (repeatable)")
    parser.add_argument("--output", type=Path, metavar="ZIP", help="new ZIP for the verified result")
    parser.add_argument("--promtool", metavar="PATH", help="installed executable for both replays")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    args = parser.parse_args(argv)
    if args.list_labels and (args.output is not None or args.promtool is not None):
        parser.error("--output and --promtool require --label")
    if args.label:
        if args.output is None:
            parser.error("--label requires --output")
        if any(not name or name in RESERVED for name in args.label):
            parser.error("empty label names, __name__ and alertname are reserved")
        if len(args.label) != len(set(args.label)):
            parser.error("select each label only once")
    # The usual parse errors and native diagnostics may contain the very
    # values being masked. Only surface fixed messages and aggregate counts.
    error = "Invalid incident ZIP. Check its manifest, rules, embedded expectations and sample data."
    try:
        if args.output is not None and os.path.lexists(args.output):
            raise FileExistsError
        bundle = load_bundle(args.bundle)
        report = inventory(bundle)
        if args.label:
            error = "Could not create the masked ZIP. Check the capture and destination."
            report = redact(bundle, report, args)
    except FileExistsError:
        parser.exit(1, "error: output file already exists\n")
    except Refused as exc:
        parser.exit(1, f"error: {exc}\n")
    except ToolError as exc:
        parser.exit(2, f"error: {exc}\n")
    except (OSError, ValueError, TypeError, KeyError, AttributeError, DecimalException, OverflowError, RecursionError):
        parser.exit(2, f"error: {error}\n")
    if args.format == "json":
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print_report(report)
    return 0
