"""Run one routing comparison and publish its verdict and report to GitHub Actions."""

from contextlib import contextmanager, ExitStack
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory


ACTION_DIR = Path(__file__).resolve().parent
ACTION_ROOT = ACTION_DIR.parent
sys.path[:0] = [str(ACTION_DIR), str(ACTION_ROOT), str(ACTION_ROOT / "scripts")]
from action_annotations import emit_error
from action_python import check_python
from alertmanager_routing import comparison_junit, normalize_routing_gates
from routing_annotations import routing_annotations
from routing_summary import publish_summary


@contextmanager
def action_amtool():
    supplied = os.environ.get("INCIDENT_AMTOOL")
    if supplied:
        yield supplied
        return
    version = os.environ.get("INCIDENT_AMTOOL_VERSION", "0.35.1")
    with TemporaryDirectory(dir=os.environ["RUNNER_TEMP"], prefix="routing-amtool-") as directory:
        subprocess.run(["bash", ACTION_ROOT / "scripts/install-amtool.sh", version, directory], check=True)
        yield str(Path(directory).absolute() / "amtool")


def main():
    before = os.environ.get("INCIDENT_BEFORE")
    after = os.environ.get("INCIDENT_AFTER")
    webhooks = [line.removesuffix("\r") for line in os.environ.get("INCIDENT_WEBHOOKS", "").split("\n") if line.strip()]
    directory = os.environ.get("INCIDENT_WEBHOOK_DIR")
    if not before or not after:
        raise ValueError("provide before and after Alertmanager configurations")
    if bool(webhooks) == bool(directory):
        raise ValueError("provide exactly one of webhooks and webhook-dir")
    if os.environ.get("INCIDENT_INCLUDE_WEBHOOK_REF") and not (directory and os.environ.get("INCIDENT_WEBHOOK_REF")):
        raise ValueError("include-webhook-ref requires webhook-dir and webhook-ref")
    selection = [f"--webhook-dir={directory}"] if directory else ["--", *webhooks]
    gate_lines = os.environ.get("INCIDENT_FAIL_ON", "any-change").splitlines()
    gates = normalize_routing_gates([line.strip() for line in gate_lines if line.strip()])
    junit = os.environ.get("INCIDENT_JUNIT", "false")
    if junit not in ("true", "false"):
        raise ValueError("junit must be true or false")
    annotations = os.environ.get("INCIDENT_ANNOTATIONS", "true").strip().lower()
    if annotations not in ("true", "false"):
        raise ValueError("annotations must be true or false")
    command = [str(ACTION_ROOT / "incident_to_promtool.py"), "compare-routing", "--format=json",
               f"--before={before}", f"--after={after}"]
    command.extend(f"--fail-on={gate}" for gate in gates)
    protected = os.environ.get("INCIDENT_PROTECT_RECEIVERS", "").replace("\r\n", "\n").split("\n")
    command.extend(f"--protect-receiver={name}" for name in protected if name)
    for option in ("before-ref", "after-ref", "webhook-ref", "include-webhook-ref", "repo"):
        value = os.environ.get("INCIDENT_" + option.upper().replace("-", "_"))
        if value:
            command.append(f"--{option}={value}")

    with ExitStack() as cleanup:
        with NamedTemporaryFile(dir=os.environ["RUNNER_TEMP"], prefix="compare-routing-",
                                suffix=".tmp", delete=False) as output:
            staging = Path(output.name).absolute()
            cleanup.callback(staging.unlink, missing_ok=True)
            with action_amtool() as amtool, check_python("Routing comparisons") as python:
                run = subprocess.run([*python, *command, f"--amtool={amtool}", *selection], stdout=output)

        if run.returncode not in (0, 1):
            return 2, None
        report = json.loads(staging.read_bytes())
        passed = run.returncode == 0
        expected_gates = gates[0] if len(gates) == 1 else list(gates)
        if not isinstance(report, dict) or report.get("passed") is not passed or report.get("fail_on") != expected_gates:
            raise ValueError("the comparison did not produce a completed routing verdict")
        summary = report["summary"]
        counts = {key: summary[key] for key in ("alerts", "changed", "removed_from")}
        if len(gates) > 1:
            counts["failed_alerts"] = summary["failed_alerts"]
        if "protected-removal" in gates:
            counts["protected_losses"] = summary["protected_losses"]
        if "integration-removal" in gates:
            counts.update((key, summary[key]) for key in ("integration_reductions", "integration_failures"))
        if "duplicate-match-increase" in gates:
            counts["duplicate_match_increases"] = summary["duplicate_match_increases"]
        if "webhook-target-removal" in gates:
            counts["webhook_target_failures"] = summary["webhook_target_failures"]
        if "resolved-webhook-loss" in gates:
            counts["resolved_webhook_failures"] = summary["resolved_webhook_failures"]
        if any(type(value) is not int or value < 0 for value in counts.values()):
            raise ValueError("the comparison did not produce valid alert counts")
        # Reserve the public name only after input discovery and report validation.
        with NamedTemporaryFile(dir=staging.parent, prefix="compare-routing-", suffix=".json", delete=False) as final:
            path = Path(final.name)
            cleanup.callback(path.unlink, missing_ok=True)
        staging.replace(path)
        outputs = [f"passed={str(passed).lower()}"]
        outputs.extend(f"{key.replace('_', '-')}={value}" for key, value in counts.items())
        paths = {"report-path": path}
        if junit == "true":
            with NamedTemporaryFile(dir=staging.parent, prefix="compare-routing-", suffix=".xml", delete=False) as xml:
                junit_path = Path(xml.name)
                cleanup.callback(junit_path.unlink, missing_ok=True)
                xml.write(comparison_junit(report))
            paths["junit-path"] = junit_path
        for key, value in paths.items():
            if "\n" in str(value) or "\r" in str(value):
                delimiter = secrets.token_hex(16)
                outputs.extend([f"{key}<<{delimiter}", str(value), delimiter])
            else:
                outputs.append(f"{key}={value}")
        report_bytes = path.stat().st_size
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as destination:
            destination.write("\n".join(outputs) + "\n")
        cleanup.pop_all()
        publish_summary(report, report_bytes=report_bytes)
        findings = routing_annotations(report) if not passed and annotations == "true" else None
        return run.returncode, findings


if __name__ == "__main__":
    # Child diagnostics can contain literal webhook paths and Alertmanager input.
    token = secrets.token_hex(16)
    print(f"::stop-commands::{token}", flush=True)
    try:
        status, findings = main()
    except (KeyError, OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"error: {error}", file=sys.stderr, flush=True)
        sys.exit(2)
    finally:
        print(f"::{token}::", flush=True)
    if findings:
        messages, location, omitted = findings
        for message in messages:
            emit_error("Alertmanager routing failed", message, location)
        if omitted:
            print(f"See the report-path output for all failed alerts ({omitted} beyond the annotation limit).", flush=True)
    sys.exit(status)
