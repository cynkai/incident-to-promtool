"""Build bounded GitHub Checks annotations from a completed routing comparison."""

from itertools import islice
import os
from pathlib import Path
import stat

from action_annotations import ANNOTATION_LIMIT, checkout_prefix, file_location, log_excerpt
from alertmanager_routing import ROUTING_GATE_COUNTS, plain_directory, routing_failure_message
from fixture_inputs import open_regular_input
from incident_to_promtool import stream_sha256
from routing_summary import changed_alerts


def candidate_location(candidate):
    directory = os.environ.get("GITHUB_WORKSPACE")
    if not directory:
        return None
    try:
        workspace = Path(directory).resolve(strict=True)
        base = Path.cwd()
        if "commit" in candidate:
            prefix = checkout_prefix(Path(os.environ.get("INCIDENT_REPO") or "."), workspace)
            if prefix is None:
                return None
            base = workspace / prefix
        path = base / candidate["path"]
        target = Path(os.path.abspath(path))
        location = file_location(target.relative_to(workspace))
        # A symlink may have the right bytes but point at an unrelated file.
        if location is None or not all(plain_directory(parent.lstat()) for parent in path.parents):
            return None
        expected = target.lstat()
        if not stat.S_ISREG(expected.st_mode):
            return None
        with open_regular_input(target) as source:
            if not os.path.samestat(expected, os.fstat(source.fileno())):
                return None
            if stream_sha256(source) != candidate["sha256"]:
                return None
        current = target.lstat()
        if (path.resolve(strict=True) == target and os.path.samestat(expected, current)
                and expected.st_mtime_ns == current.st_mtime_ns and expected.st_size == current.st_size):
            return location
    except (OSError, RuntimeError, ValueError):
        # A bare, dirty, or unavailable checkout does not affect the replay verdict.
        pass
    return None


def source_text(source):
    path = log_excerpt(source["path"], 360)
    return f"{path} at {source['commit'][:12]}" if "commit" in source else path


def routing_annotations(report):
    location = candidate_location(report["after"])
    selected = report["fail_on"]
    count_key = "failed_alerts" if isinstance(selected, list) else ROUTING_GATE_COUNTS[selected]
    total = report["summary"][count_key]
    failed = ((source, row) for source, row in changed_alerts(report) if not row["passed"])
    messages = []
    for source, row in islice(failed, min(total, ANNOTATION_LIMIT)):
        gates = row.get("failed_gates", [selected])
        detail = f"Capture {source_text(source)}, alert {row['index']}"
        if name := row["labels"].get("alertname"):
            detail += f" ({log_excerpt(name, 120)})"
        detail += f". Failed {', '.join(gates)}."
        if location is None:
            detail += f" Candidate {source_text(report['after'])}."
        reasons = [log_excerpt(routing_failure_message(row, gate), 360) for gate in gates]
        messages.append(detail + " " + " | ".join(reasons))
    return messages, location, total - len(messages)
