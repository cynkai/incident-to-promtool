"""Summarize how supplied local rule files compare with an archived baseline and candidate."""

from itertools import pairwise
import json
from os.path import commonprefix

from candidate_review_report import code


STATE_DESCRIPTIONS = {
    "unchanged": "{inputs} match both complete rule sets byte for byte.",
    "baseline": "{inputs} match the complete recorded baseline in replay order.",
    "candidate": "{inputs} match the complete archived candidate in replay order.",
    "partial": "Some slots match only the baseline and others match only the candidate.",
    "drifted": "At least one file slot differs from both archived versions.",
}
DIGEST_FIELDS = ("baseline_sha256", "current_sha256", "candidate_sha256")
RULE_TYPES = {"alert": "Alert", "record": "Recording rule"}


def manifest_location(row):
    if row["path"] is None:
        return "No current PrometheusRule"
    labels = [code(row["path"])]
    if resource := row.get("resource"):
        position = f"document {resource['document']}"
        if "item" in resource:
            position += f", item {resource['item']}"
        labels.append(position)
        name = resource.get("name")
        namespace = resource.get("namespace")
        if name and namespace:
            labels.append(code(f"{namespace}/{name}"))
        elif name:
            labels.append(code(name))
        elif namespace:
            labels.append(f"namespace {code(namespace)}")
    return "<br>".join(labels)


def rule_name_counts(inventory):
    reference = code(inventory["reference"])
    lines = ["### Rule name counts", ""]
    if not inventory["changes"]:
        lines.append(f"Alert and recording rule name counts match the archived {reference} across all rule slots.")
        return lines

    lines.extend([f"Expected counts come from the archived {reference} across all rule slots.", "",
                  "| Change | Rule type | Name | Expected | Current |",
                  "| --- | --- | --- | ---: | ---: |"])
    for row in inventory["changes"]:
        expected, current = row["reference_count"], row["current_count"]
        if current == 0:
            change = "Missing"
        elif expected == 0:
            change = "Extra"
        elif current < expected:
            change = "Reduced"
        else:
            change = "Increased"
        kind = RULE_TYPES[row["kind"]]
        lines.append(f"| {change} | {kind} | {code(row['name'])} | {expected} | {current} |")
    return lines


def printable_json_string(value):
    literal = json.dumps(value, ensure_ascii=False)
    return literal if literal.isprintable() else json.dumps(value, ensure_ascii=True)


def field_value(value):
    if value is None:
        return "Absent"
    if value == "":
        return "Empty string"
    # Show line breaks and surrounding whitespace explicitly, keeping each value in one table cell.
    if not value.isprintable() or value != value.strip():
        return "JSON " + code(printable_json_string(value))
    return code(value)


def rule_identity_cells(row):
    return f"| {code(row['group'])} | {RULE_TYPES[row['kind']]} | {code(row['name'])} |"


def rule_field_changes(fields):
    lines = [
        "### Rule fields", "",
        f"Compared with the archived {code(fields['reference'])}. A unique match has one rule on each side "
        "with the same group, type and name. Compared fields include `expr` and `labels` for all rules, "
        "plus `for`, `keep_firing_for` and `annotations` for alerts. Rules inherit their group's configured "
        "labels. A rule label overrides the group value for the same key.", "",
    ]
    if fields["changes"]:
        lines.extend(["| Group | Rule type | Name | Field | Archived value | Current value |",
                      "| --- | --- | --- | --- | --- | --- |"])
        for row in fields["changes"]:
            before = field_value(row["reference_value"])
            after = field_value(row["current_value"])
            field = row["field"]
            if "key" in row:
                field = f"{field}[{printable_json_string(row['key'])}]"
            lines.append(f"{rule_identity_cells(row)} {code(field)} | {before} | {after} |")
    else:
        lines.append("No field changes were recorded for uniquely matched rules.")
    if fields["unpaired"]:
        lines.extend(["", "#### Rules without a unique match", "",
                      "| Group | Rule type | Name | Archived count | Current count |",
                      "| --- | --- | --- | ---: | ---: |"])
        for row in fields["unpaired"]:
            lines.append(f"{rule_identity_cells(row)} {row['reference_count']} | {row['current_count']} |")
    return lines


def render_current_check(report) -> str:
    status = report["status"]
    expected = report["expectation"]
    passed = report["passed"]
    result = "Passed" if passed else "Failed"
    kubernetes = report.get("rule_format") == "kubernetes"
    files = report["files"]
    without_rules = report.get("manifests_without_rules", ())
    all_absent = bool(without_rules) and all(row["current_sha256"] is None for row in files)
    inputs = "The extracted native rules" if kubernetes else "The supplied files"
    description = ("The supplied manifests contain no `PrometheusRule` resources." if all_absent
                   else STATE_DESCRIPTIONS[status].format(inputs=inputs))
    lines = [
        f"## Current rule files for {code(report['candidate'])}", "",
        f"**{result}** for {code('--expect ' + expected)}. Current state {code(status)}.",
        description, "",
    ]
    if without_rules:
        lines.extend(["Manifests without a `PrometheusRule`", "",
                      *(f"- {code(path)}" for path in without_rules), ""])
    if not passed:
        order = "manifest and resource order" if kubernetes else "supplied file order"
        if all_absent:
            lines.append("Use `--diff --rule-format kubernetes` with the same `--against` paths to create a patch. "
                         "Applying it in an empty directory restores the candidate's native `rules-N.yml` files.")
        elif expected == "baseline" and status == "candidate":
            lines.append("The highlighted slots differ from the baseline. Use `--expect candidate` for a post-change check.")
        elif expected == "baseline":
            lines.append(f"Check the highlighted slots against the recorded baseline and verify the {order}.")
        elif status == "partial" and expected == "either":
            lines.append(f"Choose one complete rule set for the highlighted slots and verify the {order}.")
        elif kubernetes:
            lines.append("Review the highlighted slots. Use `--diff --rule-format kubernetes` with the same `--against` "
                         "manifest paths to see the changes from the extracted native rules to the candidate.")
        else:
            lines.append("Review the highlighted slots. Use `--diff` with the same `--against` paths "
                         "to see the changes from the local files to the candidate.")
        lines.append("")

    if "rule_names" in report:
        lines.extend(rule_name_counts(report["rule_names"]))
        lines.append("")
    if "rule_fields" in report:
        lines.extend(rule_field_changes(report["rule_fields"]))
        lines.append("")
    if "rule_names" in report or "rule_fields" in report:
        lines.extend(["### Rule files by slot", ""])

    # Distinct digests stay distinguishable even when their first 12 hex digits coincide.
    digests = sorted({row[field] for row in files for field in DIGEST_FIELDS if row[field] is not None})
    width = 12
    for pair in pairwise(digests):
        width = max(width, len(commonprefix(pair)) + 1)
    caption = "SHA-256 prefixes are shown in replay order. An absent file has no digest."
    source_column = "Supplied path"
    if kubernetes:
        if all_absent:
            caption = "The archived SHA-256 prefixes identify the native rule files in replay order."
        else:
            caption = ("Each current SHA-256 prefix identifies the exact native rule YAML bytes generated from a local "
                       "Kubernetes `PrometheusRule`. Document and list item numbers start at 1.")
        source_column = "Manifest and PrometheusRule"
    lines.extend([caption, "",
                  f"| Slot | {source_column} | Matches | Baseline | Current | Candidate |",
                  "| ---: | --- | --- | --- | --- | --- |"])
    for row in files:
        if kubernetes:
            path = manifest_location(row)
        else:
            path = code(row["path"]) if row["path"] is not None else "No file supplied"
        match = row["match"]
        if expected == "either":
            highlight = match == "neither" or (status == "partial" and match != "both")
        else:
            highlight = match not in (expected, "both")
        if highlight:
            match = f"**{match}**"
        hashes = [code(row[field][:width]) if row[field] is not None else "Absent" for field in DIGEST_FIELDS]
        lines.append(f"| {row['slot']} | {path} | {match} | {' | '.join(hashes)} |")
    return "\n".join(lines) + "\n"
