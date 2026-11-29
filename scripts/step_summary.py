"""Fit GitHub Actions step summaries without changing the downloadable reports."""

import shutil
import sys


STEP_SUMMARY_BYTES = 1024 * 1024
REPORT_OUTPUTS = "Full reports are available from the `report-path`, `json-report-path` and `junit-report-path` outputs."


def excerpt(value, limit):
    if len(value) <= limit:
        return value
    left = limit // 2
    return value[:left] + "…" + value[len(value) - (limit - left - 1):]


def fit_summary(budget, header, rows=(), *, footer=REPORT_OUTPUTS, total_bundles=None):
    """Render complete Markdown blocks and reserve room for the footer up front."""
    def ending(shown):
        count = "" if total_bundles is None else f"Showing {shown} of {total_bundles} bundles. "
        return ("\n" + count + footer.rstrip("\n") + "\n").encode("utf-8")

    reserved = len(ending(total_bundles))
    if reserved > budget:
        pointer = b"See `report-path` for the full report.\n"
        return pointer if len(pointer) <= budget else b""

    result = bytearray()
    for paragraph in header.strip("\n").split("\n\n"):
        block = (("\n" if result else "") + paragraph + "\n").encode("utf-8")
        if len(result) + len(block) + reserved > budget:
            return bytes(result) + ending(0)
        result.extend(block)

    shown = 0
    for row in rows:
        block = (row.rstrip("\n") + "\n").encode("utf-8")
        if len(result) + len(block) + reserved > budget:
            break
        result.extend(block)
        shown += 1
    return bytes(result) + ending(shown)


def append_step_summary(destination, markdown, compact, *, prefer_compact=False):
    try:
        with destination.open("ab") as output:
            remaining = STEP_SUMMARY_BYTES - output.tell()
            if remaining <= 0:
                return
            if not prefer_compact and markdown.stat().st_size <= remaining:
                with markdown.open("rb") as source:
                    shutil.copyfileobj(source, output)
            else:
                output.write(compact(remaining))
    except OSError:
        print("Could not write the GitHub step summary. See the report outputs for details.", file=sys.stderr)
