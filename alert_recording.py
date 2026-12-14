"""Record firing and quiet checkpoints from a trusted Prometheus rule set."""

import argparse
from decimal import InvalidOperation
import hashlib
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
    if os.path.lexists(args.output):
        raise FileExistsError(args.output)
    promtool = core.require_promtool(args.promtool)
    config = core.read_json(args.config)
    paths = [path.resolve() for path in core.capture_rule_paths(args, config)]
    if len(paths) != len(set(paths)):
        raise ValueError("duplicate rule file")
    # Promtool expands globs in rule_files. An unmatched pattern can pass
    # every quiet checkpoint even when no rules were loaded.
    if any(char in path.as_posix() for path in paths for char in "*?[\\"):
        raise ValueError("rule file paths must not contain glob metacharacters")
    sources = core.read_rule_sources(paths)
    names = selected_alerts(args, sources)
    offsets = recording_offsets(config, names)
    parent = args.output.parent.resolve()
    relative = [Path(os.path.relpath(path, parent)).as_posix() for path in paths]
    prepared = core.prepare_capture(args, config, relative, recording=True)
    supplied = prepared.fixture["tests"][0]["alert_rule_test"]
    for case in supplied:
        validate_alertname(case["alertname"])
    selected = set(names)
    extra = sum(case["alertname"] not in selected for case in supplied)
    if len(offsets) * len(names) + extra > core.MAX_TIMELINE_TICKS:
        raise ValueError(f"record supports up to {core.MAX_TIMELINE_TICKS:,} checkpoints including supplied expectations")

    probes = replay_fixture(args.output, prepared.fixture, [
        {"alertname": name, "eval_time": core.as_duration(offset), "exp_alerts": []}
        for offset in offsets for name in names
    ])
    rules = [content for _, content in sources]
    with TemporaryDirectory() as temporary:
        directory = Path(temporary).resolve()
        failures, = core.test_rule_version(promtool, [probes], [rules], directory / "baseline")
        checks, alerts = collect_checkpoints(names, offsets, supplied, failures, args.allow_silent)
        fixture = replay_fixture(args.output, prepared.fixture, checks)
        prepared.fixture["tests"] = fixture.data["tests"]
        prepared.summary.update(checkpoint_count=len(checks), recording={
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

        return core.write_capture_fixture(args.output, prepared, verify=verify)


def record_main(argv):
    parser = argparse.ArgumentParser(
        prog=f"{Path(sys.argv[0]).name} record",
        description="Generate a native promtool test at every evaluation tick from trusted baseline rules. "
                    "Review recorded labels and annotations before sharing the fixture.",
    )
    parser.add_argument("config", type=Path, help="capture config JSON, existing expectations must pass if provided")
    core.add_capture_source_options(parser)
    core.add_fixture_generation_options(parser)
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--alertname", action="append", help="alert rule to record (repeat for multiple names)")
    selection.add_argument("--all-alerts", action="store_true", help="record every declared alert name (requires [review])")
    parser.add_argument("--allow-silent", action="store_true",
                        help="permit selected rules that never fire after checking they exist (requires [review])")
    parser.add_argument("--promtool", default="promtool", help="promtool executable or path")
    parser.add_argument("--summary-format", choices=("text", "json"), default="text", help="capture summary format")
    parser.add_argument("--output", required=True, type=Path, help="new promtool YAML test file")
    args = core.parse_capture_args(parser, argv)
    try:
        summary = record(args)
    except FileExistsError:
        parser.exit(1, f"error: output file already exists: {args.output}\n")
    except (ValueError, KeyError, TypeError, AttributeError, InvalidOperation, OSError, OverflowError) as exc:
        parser.exit(1, f"error: {exc}\n")
    core.print_capture_summary(summary, args.summary_format)
    if args.summary_format == "text":
        recording = summary["recording"]
        for row in recording["alerts"]:
            print(f"{row['alertname']!r} fired at {row['firing_checkpoints']}/{recording['evaluation_ticks']} ticks.")
        print("Verified with promtool. Review the recorded labels and annotations before committing.")
    return 0
