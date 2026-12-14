"""Generate a portable local command for a completed GitHub Action comparison."""

import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import unicodedata


INLINE_COMMAND_BYTES = 8 * 1024


def markdown_safe(value):
    return all(unicodedata.category(char) not in {"Cc", "Cf", "Cs", "Zl", "Zp"} for char in value)


def working_directory_note():
    note = "Run from the same repository subdirectory as the Action."
    try:
        prefix = subprocess.check_output(["git", "rev-parse", "--show-prefix"], stderr=subprocess.DEVNULL)
    except (OSError, subprocess.CalledProcessError):
        return note
    prefix = prefix.removesuffix(b"\n").removesuffix(b"/")
    if not prefix:
        return "Run from the root of the checkout, as the Action did."
    directory = os.fsdecode(prefix)
    if len(prefix) <= 512 and markdown_safe(directory):
        delimiter = "`" * (1 + max((len(run) for run in re.findall(r"`+", directory)), default=0))
        return f"Run from the checkout subdirectory {delimiter} {directory} {delimiter}, as the Action did."
    return note


def fixture_manifest_redirect(report):
    digest = json.dumps(report["fixture_inputs_sha256"], ensure_ascii=True)
    rows = ",\n".join(json.dumps(row, ensure_ascii=True, separators=(",", ":")) for row in report["fixture_inputs"])
    # Each input occupies a JSON object line, so a path cannot become the delimiter.
    return (" <<'INCIDENT_FIXTURE_INPUTS'\n"
            f'{{"fixture_inputs_sha256":{digest},"fixture_inputs":[\n{rows}\n]}}\n'
            "INCIDENT_FIXTURE_INPUTS")


def write_replay_script(
    path: Path, argv: list[str], report: dict, *, installed_promtool: bool, archive_working_inputs: bool = False,
) -> str:
    """Write the full script and return the Markdown section for a failed review."""
    separator = argv.index("--")
    mode, *options = argv[:separator]
    inputs = argv[separator:]
    pinned = []
    for option in options:
        name = option.partition("=")[0]
        if name in ("--before-ref", "--bundle-ref"):
            option = f"{name}={report['commits']['before']}"
        elif name == "--after-ref":
            option = f"{name}={report['commits']['after']}"
        elif name == "--fixture-ref":
            option = f"{name}={report['fixture_commit']}"
        elif name == "--fixture-inputs-sha256":
            option = f"{name}={report['fixture_inputs_sha256']}"
        pinned.append(option)

    guidance = [
        "Use a clone containing the recorded commits and the incident-to-promtool CLI from this Action revision.",
        ("Use promtool 3.11.0 on PATH." if installed_promtool else
         "Use the same promtool build supplied to the Action, on PATH or via --promtool."),
    ]
    if "--rule-format=kubernetes" in options:
        guidance.append("Install PyYAML 6.0.3 in the CLI's Python environment for Kubernetes rules.")
    elif any(option.startswith("--alert-coverage=") for option in options):
        guidance.append("Install PyYAML 6.0.3 in the CLI's Python environment for alert coverage.")

    redirect = ""
    working = mode == "compare" and not any(option.startswith("--fixture-ref=") for option in options)
    if working:
        if archive_working_inputs:
            guidance.append("Save the fixture-inputs-archive-path output as working-inputs.zip beside replay.sh. "
                            "Run from the checkout or pass --repo PATH to the script. "
                            "The CLI verifies the archived inputs against the recorded SHA-256 hashes.")
        else:
            guidance.append(working_directory_note())
            guidance.append("Restore the working-tree fixtures and any capture summaries and timing policy used in CI.")
            local_files = inputs[1:]
            local_files.extend(
                option.partition("=")[2] for option in options
                if option.startswith(("--capture-summary=", "--timeline-policy=", "--timeline-fixture="))
            )
            if any(os.path.isabs(filename) for filename in local_files):
                guidance.append("Use the same layout for absolute paths, including source paths inside the timing policy.")
            if "--fixture-inputs-sha256=record" in options:
                guidance.append("The CLI verifies the recorded SHA-256 of these inputs and exits with status 2 "
                                "before replay if the local inputs differ.")
        if "fixture_inputs" in report and "fixture_inputs_sha256" in report:
            expected = f"--fixture-inputs-sha256={report['fixture_inputs_sha256']}"
            if expected not in pinned:
                pinned.append(expected)
            pinned.append("--fixture-inputs-manifest=-")
            redirect = fixture_manifest_redirect(report)
            if not archive_working_inputs:
                guidance.append("Use the reported input paths and expected hashes to identify changed files.")
    command = ["incident-to-promtool " + shlex.quote(mode), *map(shlex.quote, pinned)]
    positional = list(map(shlex.quote, inputs))
    continuation = " \\\n  "
    script = [
        "#!/bin/sh",
        *("# " + line for line in guidance),
        "# Usage: sh replay.sh [--promtool PATH] [--json-report FILE] [--junit-report FILE]",
    ]
    script_command = command.copy()
    if archive_working_inputs:
        script.extend(["case $0 in", "  */*) archive_dir=${0%/*}/ ;;", "  *) archive_dir=./ ;;", "esac"])
        script_command.append('"--fixture-inputs-archive=${archive_dir}working-inputs.zip"')
        command.append("--fixture-inputs-archive=./working-inputs.zip")
    script.append("exec " + continuation.join([*script_command, '"$@"', *positional]) + redirect)
    path.write_bytes(os.fsencode("\n".join(script) + "\n"))

    markdown = ["### Reproduce locally", "", " ".join(guidance)]
    markdown.extend([
        "",
        "The complete command is in the `replay-script-path` Action output. "
        "Run `sh replay.sh`, optionally adding `--promtool PATH`, `--json-report FILE` or `--junit-report FILE`.",
    ])
    direct = continuation.join([*command, *positional]) + redirect
    if len(os.fsencode(direct)) <= INLINE_COMMAND_BYTES and all(markdown_safe(arg) for arg in [mode, *pinned, *inputs]):
        if archive_working_inputs:
            markdown.extend(["", "For the inline command, set `--fixture-inputs-archive` to the downloaded ZIP's path."])
        longest = max((len(run) for run in re.findall(r"`+", direct)), default=0)
        fence = "`" * max(3, longest + 1)
        markdown.extend(["", fence + "sh", direct, fence])
    return "\n".join(markdown) + "\n"
