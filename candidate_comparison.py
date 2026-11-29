"""Compare named candidate rulesets against a single evaluation of the baseline."""

import argparse
from contextlib import redirect_stdout
from io import StringIO
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory

from candidate_reports import candidate_junit_report, print_candidate_report
from fixture_inputs import open_regular_input
import incident_to_promtool as core


NAME_CONTROLS = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")


def group_candidates(pairs):
    candidates = {}
    for name, filename in pairs:
        if not name.strip() or NAME_CONTROLS.search(name):
            raise ValueError(f"invalid candidate name {name!r}: use a nonblank name without control characters or line breaks")
        candidates.setdefault(name, []).append(Path(filename))
    return candidates


def snapshot_rule_sets(baseline, candidates, rule_format):
    identities = {}
    contents = {}

    def read_set(paths, label):
        sources = []
        used = {}
        try:
            for path in paths:
                if path not in identities:
                    with open_regular_input(path) as source:
                        stat = os.fstat(source.fileno())
                        key = (stat.st_dev, stat.st_ino) if stat.st_ino else path.resolve()
                        if key not in contents:
                            contents[key] = source.read()
                    identities[path] = key
                key = identities[path]
                if key in used:
                    raise ValueError(f"duplicate rule file {str(path)!r}, already supplied as {str(used[key])!r}")
                used[key] = path
                sources.append((str(path), contents[key]))
            return core.comparison_rule_bytes(sources, rule_format)
        except (OSError, ValueError, TypeError) as exc:
            raise ValueError(f"{label}: {exc}") from exc

    before = read_set(baseline, "baseline")
    proposed = {name: read_set(paths, f"candidate {name!r}") for name, paths in candidates.items()}
    return before, proposed


def test_ruleset(promtool, replay_fixtures, rules, side, label):
    try:
        with TemporaryDirectory() as temporary:
            return core.test_rule_version(promtool, replay_fixtures, rules, Path(temporary).resolve() / side)
    except (OSError, ValueError, TypeError) as exc:
        raise ValueError(f"{label}: {exc}") from exc


def evaluate_candidates(args, timing_index):
    candidates = group_candidates(args.candidate or ())
    fixtures, timelines, policy, inventory = core.load_comparison_inputs(args, timing_index)
    before, proposed = snapshot_rule_sets(args.before, candidates, args.rule_format)
    if args.vary_alert is not None:
        from rule_sweep import expand_keep_firing_for, keep_firing_for_ms

        proposed = expand_keep_firing_for(before, args.vary_alert, args.keep_firing_for)
    replay_fixtures, baseline_rules = core.comparison_replay_inputs(fixtures, [before] * len(fixtures), timelines)
    promtool = core.require_promtool(args.promtool)

    baseline_failures = test_ruleset(promtool, replay_fixtures, baseline_rules, "before", "baseline")
    results = []
    for name, rules in proposed.items():
        failures = test_ruleset(
            promtool, replay_fixtures, [rules] * len(replay_fixtures), "after", f"candidate {name!r}",
        )
        try:
            comparison = core.evaluated_comparison_report(
                fixtures, baseline_failures, failures, revisions=None, gate=args.gate, fixture_commit=None,
                timelines=timelines, timeline_policy=policy, fixture_inputs=inventory,
            )
        except (OSError, ValueError, TypeError) as exc:
            raise ValueError(f"candidate {name!r}: {exc}") from exc
        paths = args.before if args.vary_alert is not None else candidates[name]
        result = {
            "name": name, "rule_files": [str(path) for path in paths],
            "passed": core.comparison_passed(comparison), "comparison": comparison,
        }
        if args.vary_alert is not None:
            result["parameter_value_ms"] = keep_firing_for_ms(name)
        results.append(result)
    report = {
        "schema_version": 1, "passed": all(row["passed"] for row in results),
        "baseline_rule_files": [str(path) for path in args.before], "candidates": results,
    }
    if args.vary_alert is not None:
        report["sweep"] = {
            "alertname": args.vary_alert, "field": "keep_firing_for",
            "passing_values": [row["name"] for row in results if row["passed"]],
        }
    if inventory is not None:
        report["fixture_inputs_sha256"] = inventory.sha256()
        report["fixture_inputs"] = inventory.files
    return fixtures, report


def candidates_main(argv):
    parser = argparse.ArgumentParser(
        prog=f"{Path(sys.argv[0]).name} compare-candidates",
        description="Evaluate a baseline once and compare named rulesets or keep_firing_for durations for one alert.",
    )
    parser.add_argument("fixtures", metavar="FIXTURE", type=Path, nargs="+",
                        help="incident fixture paths or their recorded names in --fixture-inputs-archive")
    parser.add_argument("--before", metavar="RULE", type=Path, action="append", required=True,
                        help="baseline rule file (repeat to include additional files)")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--candidate", metavar=("NAME", "RULE"), nargs=2, action="append",
                      help="candidate name and rule file (repeat the name to add files to that ruleset)")
    mode.add_argument("--vary-alert", metavar="ALERT",
                      help="vary keep_firing_for on the single matching baseline alert "
                           "(also the default --timeline-alertname with --timeline-end)")
    parser.add_argument("--keep-firing-for", metavar="DURATION", action="append",
                        help="test this value on --vary-alert (repeat for each duration to compare)")
    core.add_working_input_options(parser)
    parser.add_argument("--rule-format", choices=("prometheus", "kubernetes"), default="prometheus",
                        help="format for all baseline and candidate rule files (default: prometheus)")
    core.add_comparison_timeline_options(parser, "fixture", path_type=Path)
    core.add_comparison_report_options(parser)
    args = parser.parse_args(argv)
    if (args.vary_alert is None) != (args.keep_firing_for is None):
        parser.error("--vary-alert and --keep-firing-for must be used together and cannot be combined with --candidate")
    if (args.vary_alert is not None and args.timeline_end is not None
            and args.timeline_alertname is None and args.timeline_policy is None):
        args.timeline_alertname = args.vary_alert
    core.validate_working_input_options(parser, args)
    timing_index = core.comparison_timeline_index(parser, args, args.fixtures, args.timeline_fixture, "fixture")
    try:
        core.validate_report_paths(args.json_report, args.junit_report)
        for destination in (args.json_report, args.junit_report):
            if destination is not None and os.path.lexists(destination):
                raise ValueError(f"report already exists: {destination}")
        fixtures, report = evaluate_candidates(args, timing_index)
        with redirect_stdout(StringIO()) as markdown:
            print_candidate_report(report)
        junit = candidate_junit_report(fixtures, report) if args.junit_report is not None else None
        core.write_reports(report, args.json_report, args.junit_report, junit)
        sys.stdout.write(markdown.getvalue())
        return int(not report["passed"])
    except (OSError, ValueError, TypeError) as exc:
        parser.exit(2, f"error: {exc}\n")
