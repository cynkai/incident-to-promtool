"""Publish the Alertmanager receiver comparison to a GitHub Actions job summary."""

from itertools import islice
import os
from pathlib import Path
import sys

from alertmanager_routing import (
    ROUTING_GATE_COUNTS, comparison_markdown, integration_reduction_text, match_count_change_text, receiver_names,
    resolved_webhook_loss_text, routing_row_changed, webhook_target_loss_text,
)
from candidate_review_report import code
from step_summary import excerpt


SUMMARY_BYTES = 900 * 1024
MAX_EXAMPLES = 20


def changed_alerts(report):
    def rows():
        for webhook in report["webhooks"]:
            for alert in webhook["alerts"]:
                yield webhook, alert

    if isinstance(report["fail_on"], list):
        # Reserve one example of each failed gate before a common failure fills the preview.
        unseen = {gate for gate in report["fail_on"] if report["summary"][ROUTING_GATE_COUNTS[gate]]}
        representatives = set()
        if unseen:
            for position, (webhook, alert) in enumerate(rows()):
                if not unseen.isdisjoint(alert["failed_gates"]):
                    unseen.difference_update(alert["failed_gates"])
                    representatives.add(position)
                    yield webhook, alert
                    if not unseen:
                        break
            for position, (webhook, alert) in enumerate(rows()):
                if not alert["passed"] and position not in representatives:
                    yield webhook, alert
        for webhook, alert in rows():
            if alert["passed"] and routing_row_changed(alert):
                yield webhook, alert
        return

    highest_priority = 1 if report["fail_on"] in ("any-change", "removal") else 2
    for priority in range(highest_priority, -1, -1):
        for webhook, alert in rows():
            detail = (alert.get("removed_protected_receivers") or alert.get("integration_reductions")
                      or alert.get("duplicate_match_increases") or alert.get("webhook_target_losses")
                      or alert.get("resolved_webhook_losses"))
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
    failed_alerts = report["summary"].get("failed_alerts")
    protected_losses = report["summary"].get("protected_losses")
    integration_failures = report["summary"].get("integration_failures")
    duplicate_increases = report["summary"].get("duplicate_match_increases")
    target_failures = report["summary"].get("webhook_target_failures")
    resolved_failures = report["summary"].get("resolved_webhook_failures")

    def footer(shown):
        omitted = total - shown
        noun = "alert" if omitted == 1 else "alerts"
        return f"\n{omitted} {noun} omitted. See `report-path` for the full JSON report.\n".encode()

    body = bytearray(f"## Alertmanager routing comparison\n\n{verdict}\n".encode())
    reserved = max(len(footer(0)), len(footer(total)))
    if len(body) + reserved > budget:
        outcome = "Passed" if report["passed"] else "Failed"
        alternatives = [verdict.encode() + b"\n" + footer(0)]
        if failed_alerts is not None:
            failed_gates = [gate for gate in report["fail_on"] if report["summary"][ROUTING_GATE_COUNTS[gate]]]
            counted = f"{outcome}. {failed_alerts}/{total} alerts failed at least one gate."
            with_gates = counted + (" Failed " + ", ".join(failed_gates) + "." if failed_gates else "")
            alternatives.extend([(with_gates + "\n").encode() + footer(0), (with_gates + "\n").encode(),
                                 (counted + "\n").encode(), f"{outcome}. {failed_alerts}/{total} failed.\n".encode()])
        elif protected_losses is not None:
            noun = "alert" if protected_losses == 1 else "alerts"
            counted = f"{outcome}. {protected_losses} {noun} lost a protected receiver.\n".encode()
            loss_noun = "loss" if protected_losses == 1 else "losses"
            shortest_count = f"{outcome}. {protected_losses} protected {loss_noun}.\n".encode()
            alternatives.extend([counted + footer(0), counted, shortest_count])
        elif integration_failures is not None:
            reduced = report["summary"]["integration_reductions"]
            counted = f"{outcome}. {integration_failures}/{total} failed, {reduced} with fewer integrations.\n".encode()
            alternatives.extend([counted + footer(0), counted, f"{outcome}. {integration_failures}/{total} failed.\n".encode()])
        else:
            for failures, reason in ((duplicate_increases, "had increased duplicate route matches"),
                                     (target_failures, "lost a baseline webhook target"),
                                     (resolved_failures, "lost a webhook target for resolved notifications")):
                if failures is not None:
                    counted = f"{outcome}. {failures}/{total} {reason}.\n".encode()
                    alternatives.extend([counted + footer(0), counted, f"{outcome}. {failures}/{total} failed.\n".encode()])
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
        if failed_alerts is not None:
            skip_allowed = failed_alerts and row["passed"]
        else:
            skip_allowed = ((protected_losses and not protected)
                            or ((integration_failures or duplicate_increases or target_failures or resolved_failures)
                                and row["passed"]))
        if not shown and skip_allowed:
            break
        failed_gates = row.get("failed_gates")
        gate_detail = f"Failed {', '.join(failed_gates)}. " if failed_gates else ""
        detail = gate_detail
        if protected:
            detail += f"Lost {preview_receivers(protected)} (protected). "
        if reductions:
            detail += f"Fewer integrations on {preview_count_change(reductions, integration_reduction_text)}. "
        if row.get("webhook_target_losses"):
            detail += preview_count_change(row["webhook_target_losses"], webhook_target_loss_text) + ". "
        if row.get("resolved_webhook_losses"):
            detail += preview_count_change(row["resolved_webhook_losses"], resolved_webhook_loss_text) + ". "
        if row.get("before_match_counts") != row.get("after_match_counts"):
            detail += preview_match_delta(row)
        entry = (f"\n- **{result}** · {code(excerpt(path, 160))}{revision}, alert {row['index']}. {detail}"
                 f"Removed {preview_receivers(row['removed_receivers'])}. "
                 f"Added {preview_receivers(row['added_receivers'])}.\n").encode()
        remaining = budget - len(body) - reserved
        if detail and not row["passed"] and len(entry) > remaining:
            if protected and failed_alerts is None:
                name = receiver_names([excerpt(protected[0], 32)])
                detail = f"Lost {name} (protected)."
            prefix = f"\n- **Fail** · {code(excerpt(path, 40))}{revision}, alert {row['index']}. "
            entry = (prefix + detail.rstrip() + "\n").encode()
            if gate_detail and len(entry) > remaining:
                entry = (prefix + gate_detail.rstrip() + "\n").encode()
        if len(entry) <= remaining:
            body.extend(entry)
            shown += 1
    return bytes(body) + footer(shown)


def publish_summary(report, *, report_bytes=0):
    counts = report["summary"]
    outcome = "Passed" if report["passed"] else "Failed"
    if "failed_alerts" in counts:
        per_gate = ", ".join(f"{gate} ({counts[ROUTING_GATE_COUNTS[gate]]})" for gate in report["fail_on"])
        verdict = (f"{outcome}. {counts['failed_alerts']}/{counts['alerts']} alerts failed at least one gate. "
                   f"Failures by gate were {per_gate}.")
    else:
        verdict = f"{outcome} under the {report['fail_on']} gate."
    verdict += (f" Changed receiver sets for {counts['changed']}/{counts['alerts']} alerts. "
                f"{counts['removed_from']} lost at least one receiver.")
    if "protected_losses" in counts:
        verdict += f" {counts['protected_losses']} lost at least one protected receiver."
    if "integration_failures" in counts:
        verdict += f" {counts['integration_reductions']} saw fewer integrations on retained receivers."
        if "failed_alerts" not in counts:
            verdict += f" {counts['integration_failures']} failed the gate."
    if "duplicate_match_increases" in counts:
        verdict += f" {counts['duplicate_match_increases']} had increased duplicate route matches."
    if "webhook_target_failures" in counts:
        verdict += f" {counts['webhook_target_failures']} lost at least one baseline webhook target."
    if "resolved_webhook_failures" in counts:
        verdict += f" {counts['resolved_webhook_failures']} lost at least one webhook target for resolved notifications."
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
