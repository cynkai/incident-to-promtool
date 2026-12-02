"""Replay the bundled incidents and export their rules, fixtures and reports."""

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

import incident_to_promtool as cli

from . import capture_demo_fixture, run_demo_cli, sample_files
from .export_example import export_example


SAMPLES = ("demo.json", "incident.matrix.json", "before.rules.yml", "after.rules.yml")
REPORTS = ("review.md", "review.json", "review.xml")


def run_rule_replay(workspace, samples, promtool, fixture, alertname, end, deadline, *, hold=None):
    for name in SAMPLES:
        document = samples.joinpath(name).read_bytes()
        if name == "after.rules.yml" and hold is not None:
            document, count = re.subn(
                rb"^        for: 2m(?=\r?$)", b"        for: " + hold.encode("ascii"), document, flags=re.MULTILINE,
            )
            if count != 1:
                raise ValueError("the bundled candidate rule must contain exactly one 'for: 2m' field")
        (workspace / name).write_bytes(document)

    capture_demo_fixture(workspace, "demo.json", fixture)
    with (workspace / "review.md").open("wb") as markdown:
        comparison = run_demo_cli(
            workspace,
            ["compare", fixture, "--before", "before.rules.yml", "--after", "after.rules.yml",
             "--capture-summary", "capture.json", "--timeline-alertname", alertname,
             "--timeline-end", end, "--timeline-fire-by", deadline, "--promtool", promtool,
             "--json-report", "review.json", "--junit-report", "review.xml"],
            stdout=markdown,
        )
    if comparison.returncode not in (0, 1):
        raise ValueError("promtool could not complete the comparison. Use a working Prometheus promtool 3.9 or later.")
    if any((workspace / name).stat().st_size == 0 for name in REPORTS):
        raise ValueError("the comparison produced an incomplete report")
    return comparison.returncode


def demo_main(argv):
    parser = argparse.ArgumentParser(
        prog="incident-to-promtool demo",
        description="Replay the bundled Prometheus alert rules or compare Alertmanager routes for payment alerts.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--candidate-for", metavar="DURATION",
                      help="how long the candidate alert condition must hold before firing (default: 2m)")
    mode.add_argument("--recovery", action="store_true",
                      help="demonstrate the 4m recovery deadline and succeed when only the held alert clears late")
    mode.add_argument("--flapping", action="store_true",
                      help="compare three alert retention choices across a brief queue dip and the final drain")
    mode.add_argument("--sweep", action="store_true",
                      help="test alert durations against payment queue incidents (requires the sweep extra). "
                           "The demo succeeds when all settings have been evaluated.")
    mode.add_argument("--holdout", action="store_true",
                      help="test nine queue alert settings on two incidents, then replay the passing rules on a "
                           "separate short spike (requires the sweep extra)")
    mode.add_argument("--routing", action="store_true",
                      help="replay a page and a warning through two routing edits and check the payment on-call receiver "
                           "(requires the routing extra and amtool)")
    mode.add_argument("--otel", action="store_true",
                      help="replay OpenTelemetry CPU metrics and check the cluster and link in a firing alert")
    mode.add_argument("--group-order", action="store_true",
                      help="replay an alert that depends on a recording rule and must fire on the first high sample")
    parser.add_argument("--for", dest="firing_durations", metavar="DURATION", action="append",
                        help="test this firing delay with --sweep and include a short queue spike; "
                             "repeat for more delays or combine with --keep-firing-for to test every pair")
    parser.add_argument("--keep-firing-for", metavar="DURATION", action="append",
                        help="retention duration to test with --sweep (repeat for more values). "
                             "With neither duration option, test 0s, 1m, 2m and 4m.")
    parser.add_argument("--output-dir", type=Path, metavar="NEW", help="save the replay inputs and reports in a new directory")
    parser.add_argument("--save-passing", action="store_true",
                        help="with --sweep and --output-dir, save passing-rules.zip. From the saved directory, "
                             "run 'incident-to-promtool export-candidate passing-rules.zip' with --list to list "
                             "candidates or --output-dir NEW to extract one. Choose among several with --candidate NAME.")
    parser.add_argument("--include-evidence", action="store_true",
                        help="with --save-passing, include the checkpoint and timing results for each passing "
                             "candidate in the archive so they can be inspected offline with export-candidate --explain")
    parser.add_argument("--promtool", metavar="PATH",
                        help="promtool executable or path (default: PROMTOOL or promtool on PATH)")
    parser.add_argument("--amtool", metavar="PATH",
                        help="with --routing, use this amtool executable (default: AMTOOL or amtool on PATH)")
    args = parser.parse_args(argv)
    if args.amtool is not None and not args.routing:
        parser.error("--amtool requires --routing")
    if args.routing and args.promtool is not None:
        parser.error("--promtool cannot be used with --routing")
    if args.include_evidence and not args.save_passing:
        parser.error("--include-evidence requires --save-passing")
    if args.save_passing and (not args.sweep or args.output_dir is None):
        parser.error("--save-passing requires --sweep and --output-dir NEW")
    if args.keep_firing_for is not None and not args.sweep:
        parser.error("--keep-firing-for requires --sweep")
    if args.firing_durations is not None and not args.sweep:
        parser.error("--for requires --sweep")
    candidate_for = args.candidate_for if args.candidate_for is not None else "2m"
    try:
        hold_ms = cli.duration_ms(candidate_for)
        if hold_ms > cli.MAX_PROMTOOL_DURATION_MS:
            raise ValueError("duration exceeds the maximum supported by promtool")
    except ValueError as exc:
        parser.error(f"--candidate-for: {exc}")
    if args.output_dir is not None and os.path.lexists(args.output_dir):
        parser.error(f"output path already exists: {args.output_dir}")
    try:
        with TemporaryDirectory(prefix="incident-payment-") as temporary:
            workspace = Path(temporary)
            if args.routing:
                from .routing import run_routing_demo

                amtool = args.amtool if args.amtool is not None else os.environ.get("AMTOOL") or "amtool"
                return run_routing_demo(workspace, amtool, args.output_dir)
            executable = args.promtool if args.promtool is not None else os.environ.get("PROMTOOL") or "promtool"
            try:
                promtool = os.path.abspath(cli.require_promtool(executable))
            except ValueError as exc:
                parser.error(f"{exc}. Install promtool from a Prometheus release and pass --promtool PATH.")
            if args.holdout:
                from .holdout import run_holdout_demo

                return run_holdout_demo(workspace, promtool, args.output_dir)
            if args.sweep:
                from .sweep import run_sweep_demo

                return run_sweep_demo(
                    workspace, promtool, args.output_dir, args.firing_durations, args.keep_firing_for,
                    save_passing=args.save_passing, include_evidence=args.include_evidence,
                )
            if args.recovery or args.flapping:
                from .recovery import run_queue_demo

                return run_queue_demo(workspace, promtool, args.output_dir, flapping=args.flapping)
            if args.group_order:
                fixture = "queue.test.yml"
                status = run_rule_replay(workspace, sample_files().joinpath("group_order"), promtool, fixture,
                                         "CheckoutQueueBacklog", "3m", "1m")
            elif args.otel:
                fixture = "cpu.test.yml"
                status = run_rule_replay(workspace, sample_files().joinpath("otel"), promtool, fixture,
                                         "CpuUtilizationHigh", "3m", "90s")
            else:
                fixture = "payment.test.yml"
                status = run_rule_replay(workspace, sample_files(), promtool, fixture, "PaymentErrorsHigh",
                                         "10m", "7m", hold=cli.as_duration(hold_ms))
                print(f"PaymentErrorsHigh baseline hold 6m, candidate hold {candidate_for}, firing deadline 7m.",
                      file=sys.stderr)
            if args.output_dir is not None:
                export_example(workspace, args.output_dir, (*SAMPLES, fixture, "capture.json", *REPORTS))
                print(f"Saved inputs and reviews (review.md, review.json, review.xml) in {args.output_dir}.", file=sys.stderr)
            sys.stdout.buffer.write((workspace / "review.md").read_bytes())
            return status
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        parser.exit(2, f"error: {exc}\n")
