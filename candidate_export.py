"""Inspect the evidence and native rule files from a passing candidate."""

import argparse
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from candidate_archive import open_candidate_archive, select_candidate
from incident_to_promtool_demo.export_example import export_example


def review_json_bytes(report):
    # Preserve POSIX paths with undecodable filename bytes as JSON escapes.
    return (json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode("utf-8", "backslashreplace")


def print_checkpoint_gate(gate):
    note = " Previously failing checkpoints are allowed by this gate." if gate == "regressions" else ""
    print(f"Checkpoint gate {gate}.{note}")


def list_candidates(archive):
    with open_candidate_archive(archive) as source:
        manifest = source.manifest
    candidates = manifest["candidates"]
    print_checkpoint_gate(manifest["gate"])
    if sweep := manifest.get("sweep"):
        print(f"Tested {', '.join(sweep['fields'])} for alert {sweep['alertname']!r}.")
    if manifest["schema_version"] == 2 or manifest.get("include_evidence"):
        print("Use --explain to read the recorded Markdown or JSON evidence for a passing candidate.")
    if "baseline_rules" in manifest:
        print("Use --diff to compare a passing candidate with the recorded baseline.")
        print("Use --check-current --against RULE to identify which version your local files match.")
    if not candidates:
        print("No passing candidates in this archive.")
        return
    print("Passing candidates in comparison order")
    for candidate in candidates:
        count = len(candidate["rules"])
        print(f"  {candidate['name']!r} ({count} rule file{'s' if count != 1 else ''})")


def explain_candidate(archive, name, report_format, previous_archives=()):
    if previous_archives:
        from candidate_review import build_candidate_review
        from candidate_review_report import render_candidate_review

        review = build_candidate_review(archive, name, previous_archives)
        if report_format == "json":
            document = review_json_bytes(review)
        else:
            document = render_candidate_review(review).encode("utf-8")
    else:
        with open_candidate_archive(archive) as source:
            source.require_evidence()
            candidate = select_candidate(source.manifest["candidates"], name)
            # Verify every selected rule hash before publishing its report.
            for _ in source.read_rules(candidate):
                pass
            document = source.read_evidence(candidate, report_format)
    sys.stdout.buffer.write(document)


def export_candidate(archive, name, destination, *, include_evidence=False):
    if os.path.lexists(destination):
        raise FileExistsError(f"output path already exists: {str(destination)!r}")
    with TemporaryDirectory(prefix="incident-passing-rules-") as directory:
        staged = Path(directory)
        filenames = []
        with open_candidate_archive(archive) as source:
            manifest = source.manifest
            if include_evidence:
                source.require_evidence()
            candidate = select_candidate(manifest["candidates"], name)
            for number, contents in enumerate(source.read_rules(candidate), start=1):
                filename = f"rules-{number}.yml"
                (staged / filename).write_bytes(contents)
                filenames.append(filename)
            count = len(filenames)
            if include_evidence:
                for report_format, filename in (("markdown", "review.md"), ("json", "review.json")):
                    (staged / filename).write_bytes(source.read_evidence(candidate, report_format))
                    filenames.append(filename)
        export_example(staged, destination, filenames)
    evidence = " with review.md and review.json" if include_evidence else ""
    print(f"Exported {count} rule file{'s' if count != 1 else ''}{evidence} "
          f"for {candidate['name']!r} to {str(destination)!r}.")
    print_checkpoint_gate(manifest["gate"])


def export_candidate_main(argv):
    parser = argparse.ArgumentParser(
        prog=f"{Path(sys.argv[0]).name} export-candidate",
        description="List passing candidates, inspect their evidence and rule changes, or export a tested native rule set.",
    )
    parser.add_argument("archive", type=Path, metavar="ARCHIVE", help="passing-rules archive from compare-candidates")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--list", action="store_true", help="show the recorded checkpoint gate and passing candidates")
    mode.add_argument("--explain", action="store_true",
                      help="write the selected candidate's recorded report to stdout")
    mode.add_argument("--diff", action="store_true",
                      help="write a unified diff from the recorded native baseline to the selected candidate")
    mode.add_argument("--check-current", action="store_true",
                      help="check ordered local rule files against the recorded baseline and selected candidate")
    mode.add_argument("--output-dir", type=Path, metavar="NEW",
                      help="new directory for rules-1.yml, rules-2.yml, etc.")
    parser.add_argument("--against", metavar="RULE", type=Path, action="append",
                        help="local rule files or rendered manifests for --diff or --check-current "
                             "(repeat in replay order)")
    parser.add_argument("--rule-format", choices=("prometheus", "kubernetes"),
                        help="format of --against files (default: prometheus). A Kubernetes render containing "
                             "resources but no PrometheusRules is compared as an empty rule set")
    parser.add_argument("--expect", choices=("either", "baseline", "candidate"),
                        help="with --check-current, require an exact match to this version (default: either)")
    parser.add_argument("--compare-rule-names", choices=("baseline", "candidate"),
                        help="with --check-current, also show which alert and recording rule name counts differ "
                             "from this archived version (requires PyYAML)")
    parser.add_argument("--compare-rule-fields", choices=("baseline", "candidate"),
                        help="with --check-current, compare expressions, configured labels, alert timing and "
                             "annotations by group, kind and rule name against this archived version (requires PyYAML)")
    parser.add_argument("--candidate", metavar="NAME",
                        help="exact passing candidate name (optional for a sole candidate)")
    parser.add_argument("--format", choices=("markdown", "json"),
                        help="report format for --explain or --check-current (default: markdown)")
    parser.add_argument("--also-passed", type=Path, metavar="EARLIER.zip", action="append",
                        help="with --explain, review the same rule files across evidence archives. "
                             "Repeat in review order, with ARCHIVE shown last")
    parser.add_argument("--include-evidence", action="store_true",
                        help="also export the recorded review.md and review.json with --output-dir")
    args = parser.parse_args(argv)
    if args.list and args.candidate is not None:
        parser.error("--candidate requires --output-dir, --explain, --diff or --check-current")
    if args.against is not None and not (args.diff or args.check_current):
        parser.error("--against requires --diff or --check-current")
    if args.rule_format is not None and not args.against:
        parser.error("--rule-format requires --against RULE")
    if args.check_current and not args.against:
        parser.error("--check-current requires at least one --against RULE")
    if args.expect is not None and not args.check_current:
        parser.error("--expect requires --check-current")
    if args.compare_rule_names is not None and not args.check_current:
        parser.error("--compare-rule-names requires --check-current")
    if args.compare_rule_fields is not None and not args.check_current:
        parser.error("--compare-rule-fields requires --check-current")
    if args.format is not None and not (args.explain or args.check_current):
        parser.error("--format requires --explain or --check-current")
    if args.also_passed and not args.explain:
        parser.error("--also-passed requires --explain")
    if args.include_evidence and args.output_dir is None:
        parser.error("--include-evidence requires --output-dir")
    try:
        if args.list:
            list_candidates(args.archive)
        elif args.explain:
            explain_candidate(args.archive, args.candidate, args.format or "markdown", args.also_passed)
        elif args.diff:
            from candidate_diff import candidate_rule_diff

            sys.stdout.buffer.write(candidate_rule_diff(args.archive, args.candidate, args.against,
                                                       rule_format=args.rule_format or "prometheus"))
        elif args.check_current:
            from candidate_state import check_current_rules
            from candidate_state_report import render_current_check

            report = check_current_rules(args.archive, args.candidate, args.against, args.expect or "either",
                                         rule_format=args.rule_format or "prometheus",
                                         compare_rule_names=args.compare_rule_names,
                                         compare_rule_fields=args.compare_rule_fields)
            document = review_json_bytes(report) if args.format == "json" else render_current_check(report).encode("utf-8")
            sys.stdout.buffer.write(document)
            return 0 if report["passed"] else 1
        else:
            export_candidate(args.archive, args.candidate, args.output_dir, include_evidence=args.include_evidence)
    except (OSError, ValueError) as exc:
        parser.exit(2, f"error: {exc}\n")
    return 0
