"""Replay the bundled payment incident against a candidate alert hold duration."""

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

import incident_to_promtool as cli

from . import sample_files
from .export_example import export_example


SAMPLES = ("demo.json", "incident.matrix.json", "before.rules.yml", "after.rules.yml")
REPORTS = ("review.md", "review.json", "review.xml")
CASE_FILES = (*SAMPLES, "payment.test.yml", "capture.json", *REPORTS)


def run_payment_replay(workspace, hold, promtool):
    samples = sample_files()
    for name in SAMPLES:
        document = samples.joinpath(name).read_bytes()
        if name == "after.rules.yml":
            document, count = re.subn(
                rb"^        for: 2m(?=\r?$)", b"        for: " + hold.encode("ascii"), document, flags=re.MULTILINE,
            )
            if count != 1:
                raise ValueError("the bundled candidate rule must contain exactly one 'for: 2m' field")
        (workspace / name).write_bytes(document)

    command = [sys.executable, str(Path(cli.__file__).resolve())]
    # The child and promtool run from a different directory than the caller.
    scratch = str(workspace.resolve())
    environment = dict(os.environ, TMPDIR=scratch, TMP=scratch, TEMP=scratch)
    with (workspace / "capture.json").open("wb") as summary:
        subprocess.run(
            [*command, "demo.json", "--matrix", "incident.matrix.json", "--output", "payment.test.yml",
             "--summary-format", "json"],
            cwd=workspace, stdout=summary, env=environment, check=True,
        )
    with (workspace / "review.md").open("wb") as markdown:
        comparison = subprocess.run(
            [*command, "compare", "payment.test.yml", "--before", "before.rules.yml", "--after", "after.rules.yml",
             "--capture-summary", "capture.json", "--timeline-alertname", "PaymentErrorsHigh",
             "--timeline-end", "10m", "--timeline-fire-by", "7m", "--promtool", promtool,
             "--json-report", "review.json", "--junit-report", "review.xml"],
            cwd=workspace, stdout=markdown, env=environment,
        )
    if comparison.returncode not in (0, 1):
        raise ValueError("promtool could not complete the comparison. Use a working Prometheus promtool 3.9 or later.")
    if any((workspace / name).stat().st_size == 0 for name in REPORTS):
        raise ValueError("the comparison produced an incomplete report")
    return comparison.returncode


def demo_main(argv):
    parser = argparse.ArgumentParser(
        prog="incident-to-promtool demo",
        description="Replay a captured payment error spike and check whether the candidate alert fires by 7m.",
    )
    parser.add_argument("--candidate-for", metavar="DURATION", default="2m",
                        help="how long the candidate alert condition must hold before firing (default: 2m)")
    parser.add_argument("--output-dir", type=Path, metavar="NEW", help="save the replay inputs and reports in a new directory")
    parser.add_argument("--promtool", metavar="PATH", default=os.environ.get("PROMTOOL") or "promtool",
                        help="promtool executable or path (default: PROMTOOL or promtool on PATH)")
    args = parser.parse_args(argv)
    try:
        hold_ms = cli.duration_ms(args.candidate_for)
        if hold_ms > cli.MAX_PROMTOOL_DURATION_MS:
            raise ValueError("duration exceeds the maximum supported by promtool")
    except ValueError as exc:
        parser.error(f"--candidate-for: {exc}")
    if args.output_dir is not None and os.path.lexists(args.output_dir):
        parser.error(f"output path already exists: {args.output_dir}")
    try:
        promtool = os.path.abspath(cli.require_promtool(args.promtool))
    except ValueError as exc:
        parser.error(f"{exc}. Install promtool from a Prometheus release and pass --promtool PATH.")

    try:
        with TemporaryDirectory(prefix="incident-payment-") as temporary:
            workspace = Path(temporary)
            status = run_payment_replay(workspace, cli.as_duration(hold_ms), promtool)
            if args.output_dir is not None:
                export_example(workspace, args.output_dir, CASE_FILES)
            print(f"PaymentErrorsHigh baseline hold 6m, candidate hold {args.candidate_for}, firing deadline 7m.",
                  file=sys.stderr)
            if args.output_dir is not None:
                print(f"Saved inputs and reviews (review.md, review.json, review.xml) in {args.output_dir}.", file=sys.stderr)
            sys.stdout.buffer.write((workspace / "review.md").read_bytes())
            return status
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(2, f"error: {exc}\n")
