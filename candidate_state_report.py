"""Summarize how supplied local rule files compare with an archived baseline and candidate."""

from itertools import pairwise
from os.path import commonprefix

from candidate_review_report import code


STATE_DESCRIPTIONS = {
    "unchanged": "The supplied files match both complete rule sets byte for byte.",
    "baseline": "The supplied files match the complete recorded baseline in replay order.",
    "candidate": "The supplied files match the complete archived candidate in replay order.",
    "partial": "Some slots match only the baseline and others match only the candidate.",
    "drifted": "At least one file slot differs from both archived versions.",
}
DIGEST_FIELDS = ("baseline_sha256", "current_sha256", "candidate_sha256")


def render_current_check(report) -> str:
    status = report["status"]
    expected = report["expectation"]
    passed = report["passed"]
    result = "Passed" if passed else "Failed"
    lines = [
        f"## Current rule files for {code(report['candidate'])}", "",
        f"**{result}** for {code('--expect ' + expected)}. Current state {code(status)}.",
        STATE_DESCRIPTIONS[status], "",
    ]
    if not passed:
        if expected == "baseline" and status == "candidate":
            lines.append("The highlighted slots differ from the baseline. Use `--expect candidate` for a post-change check.")
        elif expected == "baseline":
            lines.append("Check the highlighted slots against the recorded baseline and verify the supplied file order.")
        elif status == "partial" and expected == "either":
            lines.append("Choose one complete rule set for the highlighted slots and verify the supplied file order.")
        else:
            lines.append("Review the highlighted slots. Use `--diff` with the same `--against` paths "
                         "to see the changes from the local files to the candidate.")
        lines.append("")

    # Distinct digests stay distinguishable even when their first 12 hex digits coincide.
    files = report["files"]
    digests = sorted({row[field] for row in files for field in DIGEST_FIELDS if row[field] is not None})
    width = 12
    for pair in pairwise(digests):
        width = max(width, len(commonprefix(pair)) + 1)
    lines.extend(["SHA-256 prefixes are shown in replay order. An absent file has no digest.", "",
                  "| Slot | Supplied path | Matches | Baseline | Current | Candidate |",
                  "| ---: | --- | --- | --- | --- | --- |"])
    for row in files:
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
