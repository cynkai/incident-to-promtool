"""Publish the Alertmanager receiver comparison to a GitHub Actions job summary."""

from itertools import islice
import os
from pathlib import Path
import sys

from alertmanager_routing import (
    comparison_markdown, integration_reduction_text, match_count_change_text, receiver_names, routing_row_changed,
)
from candidate_review_report import code
from step_summary import excerpt


SUMMARY_BYTES = 900 * 1024
MAX_EXAMPLES = 20


def changed_alerts(report):
    # Show gate-specific failures before other receiver removals and allowed changes.
    highest_priority = 1 if report["fail_on"] in ("any-change", "removal") else 2
    for priority in range(highest_priority, -1, -1):
        for webhook in report["webhooks"]:
            for alert in webhook["alerts"]:
                detail = (alert.get("removed_protected_receivers") or alert.get("integration_reductions")
                          or alert.get("duplicate_match_increases"))
                rank = 2 if detail else int(bool(alert["removed_receivers"]))
                if rank == priority and routing_row_changed(alert):
                    yield webhook, alert


def preview_receivers(names):
    preview = receiver_names([excerpt(name, 80) for name in names[:3]])
    if len(names) > 3:
        preview += f" (+{len(names) - 3} more)"
    return preview


def preview_count_change(changes, render):
    first = dict(changes[0])
    first["receiver"] = excerpt(first["receiver"], 40)
    if "integration" in first:
        first["integration"] = excerpt(first["integration"], 40)
    preview = code(render(first))
    if len(changes) > 1:
        preview += f" (+{len(changes) - 1} more)"
    return preview


def preview_match_delta(row):
    increases = row["duplicate_match_increases"]
    if increases:
        return f"Increased duplicate route matches for {preview_count_change(increases, match_count_change_text)}. "
    before, after = row["before_match_counts"], row["after_match_counts"]
    changes = [{"receiver": name, "before": before.get(name, 0), "after": after.get(name, 0)}
               for name in sorted(before.keys() | after.keys()) if before.get(name) != after.get(name)]
    return f"Route match counts changed for {preview_count_change(changes, match_count_change_text)}. "


def compact_summary(report, verdict, budget):
    total = report["summary"]["alerts"]
    protected_losses = report["summary"].get("protected_losses")
    integration_failures = report["summary"].get("integration_failures")
    duplicate_increases = report["summary"].get("duplicate_match_increases")

    def footer(shown):
        omitted = total - shown
        noun = "alert" if omitted == 1 else "alerts"
        return f"\n{omitted} {noun} omitted. See `report-path` for the full JSON report.\n".encode()

    body = bytearray(f"## Alertmanager routing comparison\n\n{verdict}\n".encode())
    reserved = max(len(footer(0)), len(footer(total)))
    if len(body) + reserved > budget:
        outcome = "Passed" if report["passed"] else "Failed"
        alternatives = [verdict.encode() + b"\n" + footer(0)]
        if protected_losses is not None:
            noun = "alert" if protected_losses == 1 else "alerts"
            counted = f"{outcome}. {protected_losses} {noun} lost a protected receiver.\n".encode()
            loss_noun = "loss" if protected_losses == 1 else "losses"
            shortest_count = f"{outcome}. {protected_losses} protected {loss_noun}.\n".encode()
            alternatives.extend([counted + footer(0), counted, shortest_count])
        if integration_failures is not None:
            reduced = report["summary"]["integration_reductions"]
            counted = f"{outcome}. {integration_failures}/{total} failed, {reduced} with fewer integrations.\n".encode()
            alternatives.extend([counted + footer(0), counted, f"{outcome}. {integration_failures}/{total} failed.\n".encode()])
        if duplicate_increases is not None:
            counted = f"{outcome}. {duplicate_increases}/{total} had increased duplicate route matches.\n".encode()
            alternatives.extend([counted + footer(0), counted, f"{outcome}. {duplicate_increases}/{total} failed.\n".encode()])
        alternatives.extend([f"{outcome}. See `report-path` for the full report.\n".encode(), f"{outcome}.\n".encode()])
        for short in alternatives:
            if len(short) <= budget:
                return short
        return b""

    shown = 0
    two_revisions = "include_commit" in report.get("webhook_directory", {})
    for source, row in islice(changed_alerts(report), MAX_EXAMPLES):
        path = source["path"]
        revision = f" at {code(source['commit'][:12])}" if two_revisions else ""
        result = "Pass" if row["passed"] else "Fail"
        protected = row.get("removed_protected_receivers")
        reductions = row.get("integration_reductions")
        # Keep the failure count if none of its examples fit the remaining space.
        skip_allowed = (integration_failures or duplicate_increases) and row["passed"]
        if not shown and ((protected_losses and not protected) or skip_allowed):
            break
        detail = f"Lost {preview_receivers(protected)} (protected). " if protected else ""
        if reductions:
            detail = f"Fewer integrations on {preview_count_change(reductions, integration_reduction_text)}. "
        if "duplicate_match_increases" in row:
            detail = preview_match_delta(row)
        entry = (f"\n- **{result}** · {code(excerpt(path, 160))}{revision}, alert {row['index']}. {detail}"
                 f"Removed {preview_receivers(row['removed_receivers'])}. "
                 f"Added {preview_receivers(row['added_receivers'])}.\n").encode()
        remaining = budget - len(body) - reserved
        if detail and not row["passed"] and len(entry) > remaining:
            if protected:
                name = receiver_names([excerpt(protected[0], 32)])
                detail = f"Lost {name} (protected)."
            entry = (f"\n- **Fail** · {code(excerpt(path, 40))}{revision}, alert {row['index']}. "
                     f"{detail.rstrip()}\n").encode()
        if len(entry) <= remaining:
            body.extend(entry)
            shown += 1
    return bytes(body) + footer(shown)


def publish_summary(report, *, report_bytes=0):
    counts = report["summary"]
    outcome = "Passed" if report["passed"] else "Failed"
    verdict = (f"{outcome} under the {report['fail_on']} gate. "
               f"Changed receiver sets for {counts['changed']}/{counts['alerts']} alerts. "
               f"{counts['removed_from']} lost at least one receiver.")
    if "protected_losses" in counts:
        verdict += f" {counts['protected_losses']} lost at least one protected receiver."
    if "integration_failures" in counts:
        verdict += (f" {counts['integration_reductions']} saw fewer integrations on retained receivers. "
                    f"{counts['integration_failures']} failed the gate.")
    if "duplicate_match_increases" in counts:
        verdict += f" {counts['duplicate_match_increases']} had increased duplicate route matches."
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
