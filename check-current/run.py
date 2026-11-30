"""Run the current-rules check and publish completed JSON reports to GitHub Actions."""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from tempfile import NamedTemporaryFile


ACTION_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ACTION_ROOT))
sys.path.insert(0, str(ACTION_ROOT / "scripts"))
from action_python import check_python
from candidate_state_report import STATE_DESCRIPTIONS, render_current_check


def publish_summary(report):
    outcome = "passed" if report["passed"] else "failed"
    verdict = f"Expected {report['expectation']}. Current state {report['status']}. Check {outcome}."
    print(verdict)
    destination = os.environ.get("GITHUB_STEP_SUMMARY")
    if not destination:
        return
    markdown = render_current_check(report).encode("utf-8", "backslashreplace")
    try:
        with open(destination, "ab") as output:
            remaining = 900 * 1024 - output.tell()
            if len(markdown) > remaining:
                markdown = f"{verdict} See `report-path` for the per-file results.\n".encode("utf-8")
            if len(markdown) <= remaining:
                output.write(markdown)
    except OSError:
        print("Could not write the step summary. See the report-path output for the JSON report.", file=sys.stderr)


def main():
    archive = os.environ.get("INCIDENT_ARCHIVE", "")
    rules = [line.removesuffix("\r") for line in os.environ.get("INCIDENT_RULES", "").split("\n") if line.strip()]
    if not archive or not rules:
        raise ValueError("provide an archive and at least one rule file")
    rule_format = os.environ.get("INCIDENT_RULE_FORMAT", "prometheus")
    if rule_format not in ("prometheus", "kubernetes"):
        raise ValueError("rule-format must be prometheus or kubernetes")
    command = [
        str(ACTION_ROOT / "incident_to_promtool.py"), "export-candidate",
        "--check-current", "--format=json", f"--rule-format={rule_format}",
        f"--expect={os.environ.get('INCIDENT_EXPECT', 'either')}", *(f"--against={rule}" for rule in rules),
    ]
    if candidate := os.environ.get("INCIDENT_CANDIDATE"):
        command.append(f"--candidate={candidate}")
    yaml_required_by = "Kubernetes rule checks" if rule_format == "kubernetes" else None
    for part, checks in (("names", "Rule name comparisons"), ("fields", "Rule field comparisons")):
        reference = os.environ.get(f"INCIDENT_COMPARE_RULE_{part.upper()}")
        if reference:
            if reference not in ("baseline", "candidate"):
                raise ValueError(f"compare-rule-{part} must be baseline or candidate")
            command.append(f"--compare-rule-{part}={reference}")
            yaml_required_by = yaml_required_by or checks
    command.extend(("--", archive))

    with ExitStack() as cleanup:
        with NamedTemporaryFile(dir=os.environ["RUNNER_TEMP"], prefix="current-rules-",
                                suffix=".json", delete=False) as output:
            path = Path(output.name).absolute()
            cleanup.callback(path.unlink, missing_ok=True)
            # Diagnostics may quote an input path containing GitHub workflow command syntax.
            token = secrets.token_hex(16)
            print(f"::stop-commands::{token}", flush=True)
            try:
                with check_python(yaml_required_by) as python:
                    code = subprocess.run([*python, *command], stdout=output).returncode
            finally:
                print(f"::{token}::", flush=True)
        if code not in (0, 1):
            return 2
        report = json.loads(path.read_bytes())
        passed = code == 0
        if (not isinstance(report, dict) or report.get("passed") is not passed
                or report.get("status") not in STATE_DESCRIPTIONS
                or report.get("expectation") not in ("either", "baseline", "candidate")):
            raise ValueError("the check did not produce a complete current-rules report")
        publish_summary(report)
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as outputs:
            outputs.write(f"status={report['status']}\npassed={str(passed).lower()}\nreport-path={path}\n")
        cleanup.pop_all()
    return code


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyError, OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        sys.exit(2)
