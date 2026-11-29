"""List passing candidates or export one candidate's native Prometheus rule files."""

import argparse
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from candidate_archive import open_passing_rules
from incident_to_promtool_demo.export_example import export_example


def print_checkpoint_gate(gate):
    note = " Previously failing checkpoints are allowed by this gate." if gate == "regressions" else ""
    print(f"Checkpoint gate {gate}.{note}")


def list_candidates(archive):
    with open_passing_rules(archive) as (manifest, _):
        candidates = manifest["candidates"]
    print_checkpoint_gate(manifest["gate"])
    if sweep := manifest.get("sweep"):
        print(f"Tested {', '.join(sweep['fields'])} for alert {sweep['alertname']!r}.")
    if not candidates:
        print("No passing candidates in this archive.")
        return
    print("Passing candidates in comparison order")
    for candidate in candidates:
        count = len(candidate["rules"])
        print(f"  {candidate['name']!r} ({count} rule file{'s' if count != 1 else ''})")


def select_candidate(candidates, name):
    if not candidates:
        raise ValueError("the archive contains no passing candidates to export")
    if name is None:
        if len(candidates) == 1:
            return candidates[0]
        raise ValueError("multiple candidates passed. Use --list to see their names, "
                         "then select one with --candidate NAME.")
    for candidate in candidates:
        if candidate["name"] == name:
            return candidate
    raise ValueError(f"no passing candidate named {name!r}. Use --list to see the recorded names.")


def export_candidate(archive, name, destination):
    if os.path.lexists(destination):
        raise FileExistsError(f"output path already exists: {str(destination)!r}")
    with TemporaryDirectory(prefix="incident-passing-rules-") as directory:
        staged = Path(directory)
        filenames = []
        with open_passing_rules(archive) as (manifest, read_rules):
            candidate = select_candidate(manifest["candidates"], name)
            for number, contents in enumerate(read_rules(candidate), start=1):
                filename = f"rules-{number}.yml"
                (staged / filename).write_bytes(contents)
                filenames.append(filename)
        export_example(staged, destination, filenames)
    count = len(filenames)
    print(f"Exported {count} rule file{'s' if count != 1 else ''} for {candidate['name']!r} to {str(destination)!r}.")
    print_checkpoint_gate(manifest["gate"])


def export_candidate_main(argv):
    parser = argparse.ArgumentParser(
        prog=f"{Path(sys.argv[0]).name} export-candidate",
        description="List passing candidates or export one tested native rule set in its original file order.",
    )
    parser.add_argument("archive", type=Path, metavar="ARCHIVE", help="passing-rules archive from compare-candidates")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--list", action="store_true", help="show the recorded checkpoint gate and passing candidates")
    mode.add_argument("--output-dir", type=Path, metavar="NEW",
                      help="new directory for rules-1.yml, rules-2.yml, etc.")
    parser.add_argument("--candidate", metavar="NAME",
                        help="exact passing candidate name (optional for a sole candidate)")
    args = parser.parse_args(argv)
    if args.list and args.candidate is not None:
        parser.error("--candidate requires --output-dir")
    try:
        if args.list:
            list_candidates(args.archive)
        else:
            export_candidate(args.archive, args.candidate, args.output_dir)
    except (OSError, ValueError) as exc:
        parser.exit(2, f"error: {exc}\n")
    return 0
