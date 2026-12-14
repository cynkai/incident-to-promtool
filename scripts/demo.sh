#!/usr/bin/env bash
set -euo pipefail

usage() {
    printf 'Usage: bash scripts/demo.sh [--record | --timing | --coverage | --recovery | --flapping] [--output-dir DIR]\n'
    printf 'Use --record to generate six native promtool checks and catch two unexpected pod changes.\n'
    printf 'Use --timing to compare two versions of the payment alert against a firing deadline.\n'
    printf 'Use --coverage to replay two captures and see the effect of one missing scrape.\n'
    printf 'Use --recovery to compare when two payment queue alerts clear after the backlog drains.\n'
    printf 'Use --flapping to compare alert refires during a short dip in the queue backlog.\n'
    printf 'Use --output-dir with --record, --coverage, --recovery or --flapping to keep the replay inputs and reports.\n'
}

if [[ $# -eq 1 && ( $1 == -h || $1 == --help ) ]]; then
    usage
    exit 0
fi
mode=checkpoints
output_dir=
while (( $# )); do
    case "$1" in
        --record|--timing|--coverage|--recovery|--flapping)
            [[ $mode == checkpoints ]] || { usage >&2; exit 2; }
            mode=${1#--}
            ;;
        --output-dir)
            [[ $# -ge 2 && -z $output_dir && -n $2 && $2 != -* ]] || { usage >&2; exit 2; }
            output_dir=$2
            shift
            ;;
        *) usage >&2; exit 2 ;;
    esac
    shift
done
if [[ -n $output_dir && ( $mode == checkpoints || $mode == timing ) ]]; then
    usage >&2
    exit 2
fi
if [[ -n $output_dir ]]; then
    if [[ $output_dir != /* ]]; then output_dir="$PWD/$output_dir"; fi
    if [[ -e $output_dir || -L $output_dir ]]; then
        printf 'Output path already exists: %s\n' "$output_dir" >&2
        exit 2
    fi
fi

repo=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
if ! python=$(type -P python3); then
    printf 'Python 3.10 or later is required to run the demo.\n' >&2
    exit 2
fi
if [[ $python != /* ]]; then
    python="$PWD/$python"
fi

temporary=$(mktemp -d "${TMPDIR:-/tmp}/incident-to-promtool-demo.XXXXXXXX")
trap 'rm -rf -- "$temporary"' EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

if [[ -n ${PROMTOOL:-} ]]; then
    promtool=$PROMTOOL
    if [[ $promtool != */* ]] && ! promtool=$(type -P -- "$PROMTOOL"); then
        printf 'promtool executable not found: %s\n' "$PROMTOOL" >&2
        exit 2
    fi
elif ! promtool=$(type -P promtool); then
    printf 'Installing verified promtool 3.11.0 for the demo.\n' >&2
    bash "$repo/scripts/install-promtool.sh" 3.11.0 "$temporary" >&2
    promtool="$temporary/promtool"
fi
if [[ $promtool != /* ]]; then
    promtool="$PWD/$promtool"
fi

(
    CDPATH= cd -- "$temporary"
    # Keep subprocess scratch paths valid after leaving the caller's directory.
    export TMPDIR="$PWD"
    if [[ $mode == coverage ]]; then
        "$python" "$repo/scripts/demo-coverage.py" "$promtool" "$output_dir"
        exit
    fi
    if [[ $mode == record || $mode == recovery || $mode == flapping ]]; then
        queue_replay=("$python" "$repo/incident_to_promtool.py" demo "--$mode" --promtool "$promtool")
        if [[ -n $output_dir ]]; then
            queue_replay+=(--output-dir "$output_dir")
        fi
        "${queue_replay[@]}"
        exit
    fi
    incident="$repo/demo/demo.json"
    if [[ $mode == timing ]]; then
        incident="$repo/demo/timing.incident.json"
    fi
    "$python" "$repo/incident_to_promtool.py" "$incident" \
        --matrix "$repo/demo/incident.matrix.json" --output payment.test.yml >&2

    compare=("$python" "$repo/incident_to_promtool.py" compare payment.test.yml
        --before "$repo/demo/before.rules.yml" --promtool "$promtool")
    if [[ $mode == checkpoints ]]; then
        "${compare[@]}" --after "$repo/demo/after.rules.yml"
        exit
    fi

    compare+=(--timeline-policy "$repo/demo/timing.policy.json")
    status=0
    "${compare[@]}" --after "$repo/demo/before.rules.yml" --json-report original.json >/dev/null || status=$?
    if [[ "$status" -gt 1 ]]; then
        exit "$status"
    fi
    if [[ "$status" -eq 0 ]]; then
        printf 'The original rule unexpectedly passed the timing demo.\n' >&2
        exit 1
    fi
    "${compare[@]}" --after "$repo/demo/after.rules.yml" --json-report revised.json >/dev/null

    "$python" -B - "$repo" <<'PY'
import json
from pathlib import Path
import sys

sys.path.insert(0, sys.argv[1])
from incident_to_promtool import as_duration, format_timeline_shift


def read_candidate(path, deadline_status):
    report = json.loads(Path(path).read_text(encoding="utf-8"))
    policy = report["timeline_policy"]
    timeline, = policy["checks"]
    delay = timeline["gate"]
    deadline = timeline["deadline_gate"]
    result, = deadline["groups"]
    shift, = delay["groups"]
    expected_pass = deadline_status == "passed"
    if (not report["gate"]["passed"] or not delay["passed"] or result["status"] != deadline_status
            or policy["passed"] != expected_pass):
        sys.exit(f"Unexpected checkpoint or timing outcome in {path}.")

    checkpoints = report["summary"]["after"]
    return deadline["fire_by_ms"], (
        f"{checkpoints['matched']}/{checkpoints['total']}",
        as_duration(result["after_first_firing_offset_ms"]),
        f"{format_timeline_shift(shift['first_firing_delta_ms'])} (pass)",
        "Passed" if deadline["passed"] else "Failed",
        "Passed" if policy["passed"] else "Failed",
    )


deadline, original = read_candidate("original.json", "late")
_, revised = read_candidate("revised.json", "passed")
print("## Payment alert timing demo\n")
print(f"| Candidate | Checkpoints | First firing from replay start | Delay vs baseline | Fire by {as_duration(deadline)} | Result |")
print("| --- | ---: | ---: | --- | --- | --- |")
print("| " + " | ".join(("Original rule", *original)) + " |")
print("| " + " | ".join(("Revised rule", *revised)) + " |")
PY
)
