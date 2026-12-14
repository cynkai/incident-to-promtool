"""Compare named candidate rulesets against a single evaluation of the baseline."""

import argparse
from contextlib import contextmanager, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from candidate_archive import PassingRulesWriter, check_candidate_name, open_candidate_archive, rule_member
from candidate_reports import candidate_junit_report, print_candidate_report
from fixture_inputs import open_regular_input
import incident_to_promtool as core


def group_candidates(pairs):
    candidates = {}
    for name, filename in pairs:
        check_candidate_name(name)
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


def sweep_candidates(variants, rule_paths):
    from rule_sweep import rule_duration_ms

    for values, rules in variants:
        if len(values) == 1:
            (field, name), = values.items()
            parameters = {"parameter_value_ms": rule_duration_ms(name, field)}
        else:
            name = ", ".join(f"{field}={value}" for field, value in values.items())
            parameters = {
                "parameter_values": values,
                "parameter_values_ms": {field: rule_duration_ms(value, field) for field, value in values.items()},
            }
        yield name, rule_paths, rules, parameters


@contextmanager
def candidate_rule_sets(args, candidates):
    before, proposed = snapshot_rule_sets(args.before, candidates, args.rule_format)
    if args.from_passing is not None:
        with open_candidate_archive(args.from_passing) as source:
            selected = source.select_candidates(args.select_candidate)
            manifest = source.manifest
            origin = {"path": str(args.from_passing), "gate": manifest["gate"],
                      "candidate_count": len(manifest["candidates"])}
            if "sweep" in manifest:
                origin["sweep"] = manifest["sweep"]
            cases = (
                (row["name"], [rule_member(digest) for digest in row["rules"]], list(source.read_rules(row)), {})
                for row in selected
            )
            yield before, cases, origin
        return
    if args.vary_alert is not None:
        from rule_sweep import prepare_timing_sweep

        variants = prepare_timing_sweep(before, args.vary_alert, args.pending_for, args.keep_firing_for)
        cases = sweep_candidates(variants, args.before)
    else:
        cases = ((name, candidates[name], rules, {}) for name, rules in proposed.items())
    yield before, cases, None


def comparison_evidence(comparison):
    with redirect_stdout(StringIO(newline=os.linesep)) as markdown:
        core.print_comparison_markdown(comparison)
    return {"markdown": markdown.getvalue().encode("utf-8"), "json": core.json_document(comparison)}


def evaluate_candidates(args, timing_index, passing_writer=None):
    candidates = group_candidates(args.candidate or ())
    fixtures, timelines, policy, inventory = core.load_comparison_inputs(args, timing_index)
    results = []
    with candidate_rule_sets(args, candidates) as (before, cases, origin):
        replay_fixtures, baseline_rules = core.comparison_replay_inputs(fixtures, [before] * len(fixtures), timelines)
        promtool = core.require_promtool(args.promtool)
        baseline_failures = test_ruleset(promtool, replay_fixtures, baseline_rules, "before", "baseline")
        if args.include_baseline:
            passing_writer.add_baseline(before)
        for name, paths, rules, parameters in cases:
            failures = test_ruleset(
                promtool, replay_fixtures, [rules] * len(replay_fixtures), "after", f"candidate {name!r}",
            )
            try:
                comparison = core.evaluated_comparison_report(
                    fixtures, baseline_failures, failures, revisions=None, gate=args.gate, fixture_commit=None,
                    timelines=timelines, timeline_policy=policy, fixture_inputs=inventory,
                    alert_coverage=core.check_alert_coverage(fixtures, rules, args.alert_coverage),
                )
            except (OSError, ValueError, TypeError) as exc:
                raise ValueError(f"candidate {name!r}: {exc}") from exc
            passed = core.comparison_passed(comparison)
            if passed and passing_writer is not None:
                passing_writer.add(name, rules, evidence=comparison_evidence(comparison) if args.include_evidence else None)
            results.append({
                "name": name, "rule_files": [str(path) for path in paths],
                "passed": passed, "comparison": comparison, **parameters,
            })
    report = {
        "schema_version": 1, "passed": all(row["passed"] for row in results),
        "baseline_rule_files": [str(path) for path in args.before], "candidates": results,
    }
    if origin is not None:
        report["candidate_archive"] = origin
    if args.vary_alert is not None:
        passing = [row for row in results if row["passed"]]
        if args.pending_for is not None and args.keep_firing_for is not None:
            report["sweep"] = {
                "alertname": args.vary_alert, "fields": ["for", "keep_firing_for"],
                "passing_combinations": [row["parameter_values"] for row in passing],
            }
        else:
            report["sweep"] = {
                "alertname": args.vary_alert, "field": "for" if args.pending_for is not None else "keep_firing_for",
                "passing_values": [row["name"] for row in passing],
            }
    if inventory is not None:
        report["fixture_inputs_sha256"] = inventory.sha256()
        report["fixture_inputs"] = inventory.files
    return fixtures, report


@contextmanager
def staged_candidate_results(args, timing_index):
    destination = args.export_passing
    if destination is None:
        fixtures, report = evaluate_candidates(args, timing_index)
        yield fixtures, report, ()
        return
    with core.staged_output_file(destination, "wb") as output:
        with output, ZipFile(output, "w") as archive:
            writer = PassingRulesWriter(archive, include_evidence=args.include_evidence)
            fixtures, report = evaluate_candidates(args, timing_index, writer)
            sweep = report.get("sweep") or report.get("candidate_archive", {}).get("sweep")
            if sweep is not None:
                fields = sweep["fields"] if "fields" in sweep else [sweep["field"]]
                sweep = {"alertname": sweep["alertname"], "fields": fields}
            writer.finish(args.gate, sweep=sweep)
        yield fixtures, report, (("passing rules archive", destination, Path(output.name)),)


def candidates_main(argv):
    parser = argparse.ArgumentParser(
        prog=f"{Path(sys.argv[0]).name} compare-candidates",
        description="Evaluate a baseline once against named rulesets, timing settings or archived passing candidates.",
    )
    parser.add_argument("fixtures", metavar="FIXTURE", type=Path, nargs="+",
                        help="incident fixture paths or their recorded names in --fixture-inputs-archive")
    parser.add_argument("--before", metavar="RULE", type=Path, action="append", required=True,
                        help="baseline rule file (repeat to include additional files)")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--candidate", metavar=("NAME", "RULE"), nargs=2, action="append",
                      help="candidate name and rule file (repeat the name to add files to that ruleset)")
    mode.add_argument("--vary-alert", metavar="ALERT",
                      help="vary for, keep_firing_for or both on the single matching baseline alert "
                           "(also the default --timeline-alertname with --timeline-end)")
    mode.add_argument("--from-passing", metavar="ZIP", type=Path,
                      help="re-evaluate native rules from a passing-rules archive against the current fixtures and gates")
    parser.add_argument("--select-candidate", metavar="NAME", action="append",
                        help="select an exact name from --from-passing (repeatable, default: all in archive order)")
    parser.add_argument("--for", dest="pending_for", metavar="DURATION", action="append",
                        help="test how long the condition must hold before firing (repeat for each value)")
    parser.add_argument("--keep-firing-for", metavar="DURATION", action="append",
                        help="test how long the alert keeps firing after the condition clears "
                             "(repeat for each value, or combine with --for to test all pairs)")
    core.add_working_input_options(parser)
    parser.add_argument("--rule-format", choices=("prometheus", "kubernetes"), default="prometheus",
                        help="format for local rule files, including the baseline with --from-passing (default: prometheus)")
    core.add_comparison_timeline_options(parser, "fixture", path_type=Path)
    core.add_comparison_report_options(parser)
    parser.add_argument("--export-passing", type=Path, metavar="FILE.zip",
                        help="write a new ZIP containing the evaluated native rule files for each passing candidate")
    parser.add_argument("--include-evidence", action="store_true",
                        help="add each passing candidate's comparison Markdown and JSON to --export-passing, "
                             "including fixture paths, diagnostics and timing results. Raw samples are excluded.")
    parser.add_argument("--include-baseline", action="store_true",
                        help="add this comparison's ordered native baseline rule files to --export-passing")
    args = parser.parse_args(argv)
    if args.include_evidence and args.export_passing is None:
        parser.error("--include-evidence requires --export-passing FILE.zip")
    if args.include_baseline and args.export_passing is None:
        parser.error("--include-baseline requires --export-passing FILE.zip")
    if args.select_candidate is not None and args.from_passing is None:
        parser.error("--select-candidate requires --from-passing ZIP")
    has_values = args.pending_for is not None or args.keep_firing_for is not None
    if has_values != (args.vary_alert is not None):
        incompatible = "--from-passing" if args.from_passing is not None else "--candidate"
        parser.error("use --vary-alert with --for, --keep-firing-for or both. "
                     f"These options cannot be combined with {incompatible}.")
    if (args.vary_alert is not None and args.timeline_end is not None
            and args.timeline_alertname is None and args.timeline_policy is None):
        args.timeline_alertname = args.vary_alert
    core.validate_working_input_options(parser, args)
    timing_index = core.comparison_timeline_index(parser, args, args.fixtures, args.timeline_fixture, "fixture")
    try:
        core.validate_report_paths(args.json_report, args.junit_report)
        destinations = [path for path in (args.json_report, args.junit_report, args.export_passing) if path is not None]
        if args.export_passing is not None and len({Path(os.path.realpath(p)) for p in destinations}) != len(destinations):
            raise ValueError("JSON, JUnit and the passing rules archive require distinct output paths")
        for destination in destinations:
            if os.path.lexists(destination):
                kind = "passing rules archive" if destination == args.export_passing else "report"
                raise ValueError(f"{kind} already exists: {destination}")
        with staged_candidate_results(args, timing_index) as (fixtures, report, staged_outputs):
            with redirect_stdout(StringIO()) as markdown:
                print_candidate_report(report)
            junit = candidate_junit_report(fixtures, report) if args.junit_report is not None else None
            core.write_reports(report, args.json_report, args.junit_report, junit, staged_outputs=staged_outputs)
        sys.stdout.write(markdown.getvalue())
        return int(not report["passed"])
    except (OSError, ValueError, TypeError) as exc:
        parser.exit(2, f"error: {exc}\n")
