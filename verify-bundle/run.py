"""Run bundle verification once and publish its reports to GitHub Actions."""

from contextlib import ExitStack
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile


def input_lines(name):
    return [line.removesuffix("\r") for line in os.environ.get(name, "").split("\n") if line.strip()]


def main():
    bundles = input_lines("INCIDENT_BUNDLES")
    bundle_dir = os.environ.get("INCIDENT_BUNDLE_DIR")
    changed_since = os.environ.get("INCIDENT_CHANGED_SINCE")
    if bool(bundles) == bool(bundle_dir):
        print("Provide exactly one of bundles and bundle-dir.", file=sys.stderr)
        return 2
    if changed_since and not bundle_dir:
        print("changed-since requires bundle-dir.", file=sys.stderr)
        return 2

    repo = Path(os.environ["GITHUB_WORKSPACE"]) / os.environ.get("INCIDENT_REPO_PATH", ".")
    cli = Path(__file__).resolve().parents[1] / "incident_to_promtool.py"
    command = [
        sys.executable, "-I", str(cli), "verify-bundle", "--batch",
        f"--repo={repo}", f"--bundle-ref={os.environ.get('INCIDENT_BUNDLE_REF', 'HEAD')}",
    ]
    if bundle_dir:
        command.append(f"--bundle-dir={bundle_dir}")
    if changed_since:
        command.append(f"--changed-since={changed_since}")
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

        with markdown.open("rb") as source, open(os.environ["GITHUB_STEP_SUMMARY"], "ab") as summary:
            shutil.copyfileobj(source, summary)
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as outputs:
            print(f"report-path={markdown}", f"json-report-path={machine}", f"junit-report-path={junit}",
                  f"passed={'true' if status == 0 else 'false'}", sep="\n", file=outputs)
        cleanup.pop_all()
        return status


if __name__ == "__main__":
    sys.exit(main())
