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
from action_python import check_python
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
    if not before or not after or not webhooks:
        raise ValueError("provide before, after and at least one webhook path")
    gate = os.environ.get("INCIDENT_FAIL_ON", "any-change")
    if gate not in ("any-change", "removal"):
        raise ValueError("fail-on must be any-change or removal")
    command = [str(ACTION_ROOT / "incident_to_promtool.py"), "compare-routing", "--format=json",
               f"--before={before}", f"--after={after}", f"--fail-on={gate}"]
    for option in ("before-ref", "after-ref", "webhook-ref", "repo"):
        value = os.environ.get("INCIDENT_" + option.upper().replace("-", "_"))
        if value:
            command.append(f"--{option}={value}")

    with ExitStack() as cleanup:
        with NamedTemporaryFile(dir=os.environ["RUNNER_TEMP"], prefix="compare-routing-",
                                suffix=".json", delete=False) as output:
            path = Path(output.name).absolute()
            cleanup.callback(path.unlink, missing_ok=True)
            with action_amtool() as amtool, check_python("Routing comparisons") as python:
                run = subprocess.run([*python, *command, f"--amtool={amtool}", "--", *webhooks], stdout=output)

        if run.returncode not in (0, 1):
            return 2
        report = json.loads(path.read_bytes())
        passed = run.returncode == 0
        if not isinstance(report, dict) or report.get("passed") is not passed or report.get("fail_on") != gate:
            raise ValueError("the comparison did not produce a completed routing verdict")
        summary = report["summary"]
        counts = {key: summary[key] for key in ("alerts", "changed", "removed_from")}
        if any(type(value) is not int or value < 0 for value in counts.values()):
            raise ValueError("the comparison did not produce valid alert counts")
        outputs = [f"passed={str(passed).lower()}", f"alerts={counts['alerts']}", f"changed={counts['changed']}",
                   f"removed-from={counts['removed_from']}"]
        if "\n" in str(path) or "\r" in str(path):
            delimiter = secrets.token_hex(16)
            outputs.extend([f"report-path<<{delimiter}", str(path), delimiter])
        else:
            outputs.append(f"report-path={path}")
        report_bytes = path.stat().st_size
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as destination:
            destination.write("\n".join(outputs) + "\n")
        cleanup.pop_all()
        publish_summary(report, report_bytes=report_bytes)
        return run.returncode


if __name__ == "__main__":
    # Child diagnostics can contain literal webhook paths and Alertmanager input.
    token = secrets.token_hex(16)
    print(f"::stop-commands::{token}", flush=True)
    try:
        sys.exit(main())
    except (KeyError, OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"error: {error}", file=sys.stderr, flush=True)
        sys.exit(2)
    finally:
        print(f"::{token}::", flush=True)
