"""Summarize how supplied local rule files compare with an archived baseline and candidate."""

from itertools import pairwise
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
