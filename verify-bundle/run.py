"""Run bundle verification once and publish its reports to GitHub Actions."""

from contextlib import ExitStack
from itertools import chain, islice
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile


ACTION_ROOT = Path(__file__).resolve().parents[1]
# The isolated interpreter imports report helpers from the action's own checkout.
sys.path[:0] = [str(ACTION_ROOT), str(ACTION_ROOT / "scripts")]
from incident_to_promtool import (
    VERIFICATION_TABLE, verification_counts, verification_failures, verification_provenance, verification_table_row,
)
from action_annotations import ANNOTATION_LIMIT, checkout_prefix, committed_location, emit_error, log_excerpt
from step_summary import append_step_summary, fit_summary


def input_lines(name):
    return [line.removesuffix("\r") for line in os.environ.get(name, "").split("\n") if line.strip()]


def compact_summary(report, max_bundles, budget):
    def display(value):
        return log_excerpt(value, 1024)

    bundles = report["bundles"]
    header = ["## Incident bundle verification", verification_counts(report["summary"]),
              *verification_provenance(report, display)]
    header.append(VERIFICATION_TABLE if bundles else "No ZIPs were added or changed in this directory.")
    failed = (bundle for bundle in bundles if bundle["status"] != "passed")
    passed = (bundle for bundle in bundles if bundle["status"] == "passed")
    preview = islice(chain(failed, passed), min(max_bundles, len(bundles)))
    rows = (verification_table_row(bundle, display) for bundle in preview)
    return fit_summary(budget, "\n\n".join(header), rows, total_bundles=len(bundles))


def emit_annotations(report, repo, workspace):
    failed = [row for row in report["bundles"] if row["status"] != "passed"]
    prefix = checkout_prefix(repo, workspace)
    for row in failed[:ANNOTATION_LIMIT]:
        path = row["bundle_path"]
        if row["status"] == "error":
            title, detail = "Bundle verification error", row["error"]
        else:
            title = {
                "coverage_failed": "Bundle coverage failed",
                "replay_failed": "Bundle replay failed",
                "coverage_and_replay_failed": "Bundle coverage and replay failed",
            }[row["status"]]
            detail = " ".join(verification_failures(row))
        # Archive diagnostics often already begin with the ZIP or ZIP!member path.
        if detail.startswith((path + ": ", path + "!")):
            detail = detail[len(path):]
        else:
            detail = ": " + detail
        message = log_excerpt(path, 1024) + log_excerpt(detail, 3072)
        emit_error(title, message, committed_location(prefix, path))
    if len(failed) > ANNOTATION_LIMIT:
        omitted = len(failed) - ANNOTATION_LIMIT
        print(f"See the verification reports for all {len(failed)} failures ({omitted} beyond the annotation limit).")


def main():
    raw_limit = os.environ.get("INCIDENT_SUMMARY_MAX_BUNDLES", "25").strip()
    try:
        max_bundles = int(raw_limit) if re.fullmatch(r"[0-9]+", raw_limit) else 0
    except ValueError:
        max_bundles = 0
    if max_bundles < 1:
        print("summary-max-bundles must be a positive integer.", file=sys.stderr)
        return 2
    annotations = os.environ.get("INCIDENT_ANNOTATIONS", "true").strip().lower()
    if annotations not in ("true", "false"):
        print("annotations must be true or false.", file=sys.stderr)
        return 2
    replay = os.environ.get("INCIDENT_REPLAY", "false").strip().lower()
    if replay not in ("true", "false"):
        print("replay must be true or false.", file=sys.stderr)
        return 2
    promtool = os.environ.get("INCIDENT_PROMTOOL_PATH")
    if promtool and replay != "true":
        print("promtool-path requires replay to be true.", file=sys.stderr)
        return 2
    bundles = input_lines("INCIDENT_BUNDLES")
    bundle_dir = os.environ.get("INCIDENT_BUNDLE_DIR")
    changed_since = os.environ.get("INCIDENT_CHANGED_SINCE")
    if bool(bundles) == bool(bundle_dir):
        print("Provide exactly one of bundles and bundle-dir.", file=sys.stderr)
        return 2
    if changed_since and not bundle_dir:
        print("changed-since requires bundle-dir.", file=sys.stderr)
        return 2

    workspace = Path(os.environ["GITHUB_WORKSPACE"])
    repo = workspace / os.environ.get("INCIDENT_REPO_PATH", ".")
    cli = ACTION_ROOT / "incident_to_promtool.py"
    command = [
        sys.executable, "-E", "-S", str(cli), "verify-bundle", "--batch",
        f"--repo={repo}", f"--bundle-ref={os.environ.get('INCIDENT_BUNDLE_REF', 'HEAD')}",
    ]
    if bundle_dir:
        command.append(f"--bundle-dir={bundle_dir}")
    if changed_since:
        command.append(f"--changed-since={changed_since}")
    if replay == "true":
        command.append("--replay")
        if promtool:
            command.append(f"--promtool={promtool}")
    if max_gap := os.environ.get("INCIDENT_BUNDLE_MAX_GAP"):
        command.append(f"--max-gap={max_gap}")
    if policy := os.environ.get("INCIDENT_BUNDLE_COVERAGE_POLICY"):
        command.append(f"--bundle-coverage-policy={policy}")
    for metric in input_lines("INCIDENT_BUNDLE_REQUIRED_METRICS"):
        command.append(f"--require-metric={metric.strip()}")

    with ExitStack() as cleanup:
        directory = Path(tempfile.mkdtemp(prefix="incident-verification.", dir=os.environ["RUNNER_TEMP"]))
        cleanup.callback(shutil.rmtree, directory)
        markdown = directory / "verification.md"
        machine = directory / "verification.json"
        junit = directory / "verification.xml"
        command.extend(["--json-report", str(machine), "--junit-report", str(junit)])
        if bundles:
            command.extend(["--", *bundles])
        # Git diagnostics can quote repository-supplied text in the runner log.
        token = secrets.token_hex(16)
        print(f"::stop-commands::{token}", flush=True)
        try:
            with markdown.open("wb") as output:
                status = subprocess.run(command, stdout=output).returncode
        finally:
            print(f"::{token}::", flush=True)

        if status not in (0, 1, 2) or not all(
            path.is_file() and path.stat().st_size for path in (markdown, machine, junit)
        ):
            if status != 2:
                print("Bundle verification did not produce complete reports.", file=sys.stderr)
            return 2

        with machine.open("rb") as source:
            report = json.load(source)
        append_step_summary(
            Path(os.environ["GITHUB_STEP_SUMMARY"]), markdown, lambda budget: compact_summary(report, max_bundles, budget),
            prefer_compact=len(report["bundles"]) > max_bundles,
        )
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as outputs:
            print(f"report-path={markdown}", f"json-report-path={machine}", f"junit-report-path={junit}",
                  f"passed={'true' if status == 0 else 'false'}", sep="\n", file=outputs)
        cleanup.pop_all()
        if status != 0 and annotations == "true":
            emit_annotations(report, repo, workspace)
        return status


if __name__ == "__main__":
    sys.exit(main())
