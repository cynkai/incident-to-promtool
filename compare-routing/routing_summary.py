"""Publish the Alertmanager receiver comparison to a GitHub Actions job summary."""

from itertools import islice
import os
from pathlib import Path
import sys

from alertmanager_routing import comparison_markdown, receiver_names
from candidate_review_report import code
from step_summary import excerpt


SUMMARY_BYTES = 900 * 1024
MAX_EXAMPLES = 20


def changed_alerts(report):
    # A lost receiver is actionable even when additions are allowed.
    for has_removals in (True, False):
        for webhook in report["webhooks"]:
            for alert in webhook["alerts"]:
                if alert["changed"] and bool(alert["removed_receivers"]) == has_removals:
                    yield webhook["path"], alert


def preview_receivers(names):
    preview = receiver_names([excerpt(name, 80) for name in names[:3]])
    if len(names) > 3:
        preview += f" (+{len(names) - 3} more)"
    return preview


def compact_summary(report, verdict, budget):
    total = report["summary"]["alerts"]

    def footer(shown):
        omitted = total - shown
        noun = "alert" if omitted == 1 else "alerts"
        return f"\n{omitted} {noun} omitted. See `report-path` for the full JSON report.\n".encode()

    body = bytearray(f"## Alertmanager routing comparison\n\n{verdict}\n".encode())
    reserved = max(len(footer(0)), len(footer(total)))
    if len(body) + reserved > budget:
        outcome = "Passed" if report["passed"] else "Failed"
        for short in (verdict.encode() + b"\n" + footer(0),
                      f"{outcome}. See `report-path` for the full report.\n".encode(), f"{outcome}.\n".encode()):
            if len(short) <= budget:
                return short
        return b""

    shown = 0
    for path, row in islice(changed_alerts(report), MAX_EXAMPLES):
        result = "Pass" if row["passed"] else "Fail"
        entry = (f"\n- **{result}** · {code(excerpt(path, 160))}, alert {row['index']}. "
                 f"Removed {preview_receivers(row['removed_receivers'])}. "
                 f"Added {preview_receivers(row['added_receivers'])}.\n").encode()
        if len(body) + len(entry) + reserved <= budget:
            body.extend(entry)
            shown += 1
    return bytes(body) + footer(shown)


def publish_summary(report, *, report_bytes=0):
    counts = report["summary"]
    outcome = "Passed" if report["passed"] else "Failed"
    verdict = (f"{outcome} under the {report['fail_on']} gate. "
               f"Changed receiver sets for {counts['changed']}/{counts['alerts']} alerts. "
               f"{counts['removed_from']} lost at least one receiver.")
    print(verdict)
    destination = os.environ.get("GITHUB_STEP_SUMMARY")
    if not destination:
        return
    try:
        with Path(destination).open("ab") as output:
            occupied = output.tell()
            separator = b"\n\n" if occupied else b""
            remaining = SUMMARY_BYTES - occupied - len(separator)
            if remaining <= 0:
                return
            # The JSON size cheaply detects a large corpus or a single very large label.
            if report_bytes <= remaining:
                full = (comparison_markdown(report) + "\n").encode()
                if len(full) <= remaining:
                    output.write(separator + full)
                    return
            compact = compact_summary(report, verdict, remaining)
            if compact:
                output.write(separator + compact)
    except OSError:
        print("Could not write the GitHub step summary. See the report-path output.", file=sys.stderr)
