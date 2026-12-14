"""Record firing and quiet checkpoints from a trusted Prometheus rule set."""

import argparse
from datetime import timedelta
from decimal import Decimal, DecimalException
import hashlib
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import incident_to_promtool as core
from prometheus_rules import iter_rule_definitions, valid_prometheus_name
from timeline_labels import recorded_alerts


def validate_alertname(name):
    # The alert name is an unquoted line in promtool's JUnit diagnostics.
    if (not valid_prometheus_name(name) or not name.strip()
            or "\n" in name or "\r" in name or core.XML_INVALID.search(name)):
        raise ValueError("record requires nonblank single-line alert names valid in JUnit XML")


def selected_alerts(args, sources):
    names = args.alertname or []
    if len(names) != len(set(names)):
        raise ValueError("duplicate --alertname, select each name only once")
    if args.all_alerts or args.allow_silent:
        hint = "--all-alerts and --allow-silent require PyYAML 6. Install 'incident-to-promtool[review]'."
        definitions = iter_rule_definitions(sources, dependency_error=hint, review=True)
        declared = {name for _, kind, name, _, _ in definitions if kind == "alert"}
        if args.all_alerts:
            names = sorted(declared)
            if not names:
                raise ValueError("the supplied files contain no alert rules")
        for name in names:
            if name not in declared:
                raise ValueError(f"no alert rule named {name!r} in the supplied files")
    for name in names:
        validate_alertname(name)
    return names


def recording_offsets(config, names):
    (_, start), (_, end) = core.capture_window(config)
    evaluation = core.duration_ms(config["evaluation_interval"])
    if not 0 < evaluation <= core.MAX_PROMTOOL_DURATION_MS:
        raise ValueError("evaluation_interval must be a positive supported duration")
    offsets = range(0, end - start + 1, evaluation)
    if offsets[-1] > core.MAX_PROMTOOL_DURATION_MS:
        raise ValueError("last evaluation tick exceeds promtool's supported duration")
    if len(offsets) * len(names) > core.MAX_TIMELINE_TICKS:
        raise ValueError(f"record supports up to {core.MAX_TIMELINE_TICKS:,} alert checkpoints per capture, "
                         "shorten the window or select fewer alerts")
    return offsets


def validate_source(parser, args):
    if args.config is not None:
        if (args.start is not None or args.end is not None or args.evaluation_interval is not None
                or args.sample_interval is not None or args.selector or args.auto_selectors):
            parser.error("provide capture settings either in the config file or directly on the command line")
        return
    if not args.rule_file:
        parser.error("--rule-file is required without a capture config")
    if (args.start is None) != (args.end is None):
        parser.error("provide --start and --end together")
    if args.matrix:
        if args.selector or args.auto_selectors:
            parser.error("--selector and --auto-selectors require --prometheus-url")
        if args.matrix.count(Path("-")) > 1:
            parser.error("standard input can only be read once with --matrix -")
    elif args.start is None or not (args.selector or args.auto_selectors):
        parser.error("live recording requires --start, --end and either --selector or --auto-selectors")
    if args.round_up and args.sample_interval in (None, "auto"):
        parser.error("--round-up requires a fixed --sample-interval")


def read_matrices(paths):
    for path in paths:
        if path == Path("-"):
            yield json.load(sys.stdin, parse_float=Decimal)
        else:
            yield core.read_json(path)


def infer_window(paths):
    # Consume each response once, including stdin. Merge overlapping series
    # before calculating the common origin across all selectors.
    samples = core.capture_samples(read_matrices(paths), None, None)
    first = min(min(series.samples) for series in samples.values())
    last = max(max(series.samples) for series in samples.values())
    if first == last:
        raise ValueError("cannot infer a window from one timestamp, supply --start and --end")
    start = (core.EPOCH + timedelta(milliseconds=first)).isoformat()
    end = (core.EPOCH + timedelta(milliseconds=last)).isoformat()
    for name, series in samples.items():
        offsets = {timestamp - first: value for timestamp, value in series.samples.items()}
        samples[name] = core.CapturedSeries(series.labels, offsets, series.nonfinite_counts)
    return start, end, samples


def prepare_direct_capture(args, sources, names, relative):
    inferred = args.start is None
    config = {
        "start": args.start, "end": args.end,
        "sample_interval": "auto" if args.sample_interval is None else args.sample_interval,
        "evaluation_interval": "1m" if args.evaluation_interval is None else args.evaluation_interval,
        "selectors": args.selector,
    }
    if inferred:
        config["start"], config["end"], samples = infer_window(args.matrix)
    offsets = recording_offsets(config, names)
    if args.matrix:
        source = {"kind": "matrix", "matrix_count": len(args.matrix), "window": "inferred" if inferred else "explicit"}
    else:
        source = {"kind": "prometheus", "window": "explicit",
                  "selector_mode": "auto" if args.auto_selectors else "explicit"}

    def plan(request_json):
        from capture_planner import plan_capture

        result = plan_capture(sources, names, lambda expr: core.fetch_promql_ast(request_json, expr))
        selectors = result["selectors"]
        if not selectors:
            raise ValueError("no raw selectors found in the selected rules, provide --selector explicitly")
        source["selector_count"] = len(selectors)
        return selectors

    def load_samples(args, config, end, begin_ms, end_ms, *, allow_empty):
        if inferred:
            return samples
        if args.matrix:
            matrices = read_matrices(args.matrix)
        else:
            if args.selector:
                source["selector_count"] = len(args.selector)
            matrices = core.capture_matrices(args, config, end, end_ms - begin_ms,
                                             plan_selectors=plan if args.auto_selectors else None)
        return core.capture_samples(matrices, begin_ms, end_ms, allow_empty=allow_empty)

    prepared = core.prepare_capture(args, config, relative, recording=True, sample_loader=load_samples)
    return prepared, offsets, source, config


def replay_fixture(path, data, cases):
    group, = data["tests"]
    keys = {(case["alertname"], core.duration_ms(case["eval_time"])) for case in cases}
    tests = [{**group, "alert_rule_test": cases}]
    return core.ReplayFixture(path, {**data, "tests": tests}, [keys], None, None)


def collect_checkpoints(names, offsets, supplied, failures, allow_silent):
    # Never replace a user's expectation, including a deliberate assertion of silence.
    checks = {(core.duration_ms(case["eval_time"]), case["alertname"]): case for case in supplied}
    alerts = []
    for name in names:
        firing = []
        for offset in offsets:
            detail = failures.get((1, name, offset))
            expected = recorded_alerts(detail, name) if detail is not None else []
            if expected:
                firing.append(offset)
                # A template execution error can be rendered as an ordinary
                # string that would also pass a subsequent promtool replay.
                for alert in expected:
                    for fields in alert.values():
                        if any(value.startswith("<error expanding template: ") and value.endswith(">")
                               for value in fields.values()):
                            raise ValueError(f"error expanding template for {name!r} at {core.as_duration(offset)}")
            checks.setdefault((offset, name), {
                "eval_time": core.as_duration(offset), "alertname": name, "exp_alerts": expected,
            })
        if not firing and not allow_silent:
            raise ValueError(f"{name!r} never fired. Check the alert name and capture window, "
                             "or use --allow-silent to record a declared rule that stays quiet.")
        alerts.append({
            "alertname": name, "firing_checkpoints": len(firing),
            "first_firing_offset_ms": firing[0] if firing else None,
            "last_firing_offset_ms": firing[-1] if firing else None,
        })
    return [checks[key] for key in sorted(checks)], alerts


def record(args):
    destination = args.bundle or args.output
    if os.path.lexists(destination):
        raise FileExistsError(destination)
    promtool = core.require_promtool(args.promtool)
    config = core.read_json(args.config) if args.config else None
    paths = [path.resolve() for path in core.capture_rule_paths(args, config)]
    if len(paths) != len(set(paths)):
        raise ValueError("duplicate rule file")
    if args.bundle:
        relative = core.bundled_rule_paths(len(paths))
    else:
        # Promtool expands globs in rule_files. An unmatched pattern can pass
        # every quiet checkpoint even when no rules were loaded.
        if any(char in path.as_posix() for path in paths for char in "*?[\\"):
            raise ValueError("rule file paths must not contain glob metacharacters")
        parent = destination.parent.resolve()
        relative = [Path(os.path.relpath(path, parent)).as_posix() for path in paths]
    sources = core.read_rule_sources(paths)
    names = selected_alerts(args, sources)
    source = None
    if args.config is None:
        prepared, offsets, source, config = prepare_direct_capture(args, sources, names, relative)
    else:
        offsets = recording_offsets(config, names)
        prepared = core.prepare_capture(args, config, relative, recording=True)
    supplied = prepared.fixture["tests"][0]["alert_rule_test"]
    for case in supplied:
        validate_alertname(case["alertname"])
    selected = set(names)
    extra = sum(case["alertname"] not in selected for case in supplied)
    if len(offsets) * len(names) + extra > core.MAX_TIMELINE_TICKS:
        raise ValueError(f"record supports up to {core.MAX_TIMELINE_TICKS:,} checkpoints including supplied expectations")

    probes = replay_fixture(destination, prepared.fixture, [
        {"alertname": name, "eval_time": core.as_duration(offset), "exp_alerts": []}
        for offset in offsets for name in names
    ])
    rules = [content for _, content in sources]
    with TemporaryDirectory() as temporary:
        directory = Path(temporary).resolve()
        failures, = core.test_rule_version(promtool, [probes], [rules], directory / "baseline")
        checks, alerts = collect_checkpoints(names, offsets, supplied, failures, args.allow_silent)
        fixture = replay_fixture(destination, prepared.fixture, checks)
        prepared.fixture["tests"] = fixture.data["tests"]
        prepared.summary.update(checkpoint_count=len(checks), recording={
            **({"source": source} if source else {}),
            "evaluation_ticks": len(offsets), "last_offset_ms": offsets[-1],
            "supplied_checkpoints": len(supplied), "added_checkpoints": len(checks) - len(supplied),
            "alerts": alerts,
            "rule_files": [{"path": name, "sha256": hashlib.sha256(content).hexdigest()}
                           for name, content in zip(relative, rules)],
        })

        def verify(staged):
            # Re-run the exact bytes beside their destination, so the relative
            # rule paths, recorded labels and existing expectations are tested.
            mismatches, = core.run_rule_tests(promtool, [fixture], [staged], directory)
            if mismatches:
                _, name, offset = next(iter(mismatches))
                authored = any(case["alertname"] == name and core.duration_ms(case["eval_time"]) == offset
                               for case in supplied)
                kind = "supplied expectation" if authored else "recorded checkpoint"
                raise ValueError(f"{kind} for {name!r} at {core.as_duration(offset)} did not match the baseline")
            for path, content in zip(paths, rules):
                if path.read_bytes() != content:
                    raise ValueError(f"rule file changed while recording: {path}")

        if args.bundle:
            return core.write_prepared_bundle(args, destination, config, prepared, rules, verify=verify)
        return core.write_capture_fixture(destination, prepared, verify=verify)


def record_main(argv):
    parser = argparse.ArgumentParser(
        prog=f"{Path(sys.argv[0]).name} record",
        description="Generate a native promtool test at every evaluation tick from trusted baseline rules. "
                    "Review recorded labels and annotations before sharing the fixture.",
    )
    parser.add_argument("config", type=Path, nargs="?",
                        help="optional capture config JSON, existing expectations must pass if provided")
    core.add_capture_source_options(parser)
    core.add_fixture_generation_options(parser)
    direct = parser.add_argument_group("without a config (requires --rule-file, use --matrix - for stdin)")
    direct.add_argument("--start", help="inclusive ISO 8601 timestamp with timezone (default: earliest matrix sample)")
    direct.add_argument("--end", help="inclusive ISO 8601 timestamp with timezone (default: latest matrix sample)")
    direct.add_argument("--evaluation-interval", help="rule evaluation interval (default: 1m)")
    direct.add_argument("--sample-interval", help="input sample interval (default: auto)")
    selectors = direct.add_mutually_exclusive_group()
    selectors.add_argument("--selector", action="append", help="raw metric selector to query from Prometheus (repeatable)")
    selectors.add_argument("--auto-selectors", action="store_true",
                           help="send selected rule expressions and their dependencies to the Prometheus query parser "
                                "to find raw selectors (requires [planner])")
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--alertname", action="append", help="alert rule to record (repeat for multiple names)")
    selection.add_argument("--all-alerts", action="store_true", help="record every declared alert name (requires [review])")
    parser.add_argument("--allow-silent", action="store_true",
                        help="permit selected rules that never fire after checking they exist (requires [review])")
    parser.add_argument("--promtool", default="promtool", help="promtool executable or path")
    parser.add_argument("--summary-format", choices=("text", "json"), default="text", help="capture summary format")
    output = parser.add_mutually_exclusive_group(required=True)
    output.add_argument("--output", type=Path, help="new promtool YAML test file referencing the original rules")
    output.add_argument("--bundle", type=Path, metavar="ZIP",
                        help="new portable ZIP including the test, full rules, raw samples and verification manifest")
    args = core.parse_capture_args(parser, argv)
    validate_source(parser, args)
    try:
        summary = record(args)
    except FileExistsError:
        parser.exit(1, f"error: output file already exists: {args.bundle or args.output}\n")
    except (ValueError, KeyError, TypeError, AttributeError, DecimalException, OSError, OverflowError, RecursionError) as exc:
        parser.exit(1, f"error: {exc}\n")
    core.print_capture_summary(summary, args.summary_format, destination=args.bundle)
    if args.summary_format == "text":
        recording = summary["recording"]
        if "source" in recording:
            print(f"Recorded {summary['start']} to {summary['end']} "
                  f"at {core.as_duration(summary['evaluation_interval_ms'])} evaluation intervals.")
        for row in recording["alerts"]:
            print(f"{row['alertname']!r} fired at {row['firing_checkpoints']}/{recording['evaluation_ticks']} ticks.")
        if args.bundle:
            print("Verified with promtool. Review the rules, raw samples, labels and annotations before sharing.")
        else:
            print("Verified with promtool. Review the recorded labels and annotations before committing.")
    return 0
