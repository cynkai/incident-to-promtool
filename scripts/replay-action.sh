#!/usr/bin/env bash
set -euo pipefail

: "${GITHUB_OUTPUT:?GITHUB_OUTPUT is required}"
: "${GITHUB_STEP_SUMMARY:?GITHUB_STEP_SUMMARY is required}"
cd -- "${GITHUB_WORKSPACE:-.}"
cd -- "$INCIDENT_REPO_PATH"

nonempty_path_lines() {
    local path
    while IFS= read -r path; do
        path=${path%$'\r'}
        if [[ "$path" =~ [^[:space:]] ]]; then
            printf '%s\n' "$path"
        fi
    done <<< "$1"
}

boolean_input() {
    if [[ "$2" =~ ^[[:space:]]*[Tt][Rr][Uu][Ee][[:space:]]*$ ]]; then
        printf 'true\n'
    elif [[ "$2" =~ ^[[:space:]]*[Ff][Aa][Ll][Ss][Ee][[:space:]]*$ ]]; then
        printf 'false\n'
    else
        printf '%s must be true or false.\n' "$1" >&2
        return 2
    fi
}

bundle=${INCIDENT_BUNDLE:-}
bundle_max_gap=${INCIDENT_BUNDLE_MAX_GAP:-}
bundle_coverage_policy=${INCIDENT_BUNDLE_COVERAGE_POLICY:-}
fixture=${INCIDENT_FIXTURE:-}
fixture_ref=${INCIDENT_FIXTURE_REF:-}
capture_summaries=${INCIDENT_CAPTURE_SUMMARIES:-}
fixture_paths=()
while IFS= read -r fixture_path; do
    fixture_paths+=("$fixture_path")
done < <(nonempty_path_lines "${INCIDENT_FIXTURES:-}")
bundle_paths=()
while IFS= read -r bundle_path; do
    bundle_paths+=("$bundle_path")
done < <(nonempty_path_lines "${INCIDENT_BUNDLES:-}")
required_metric_arguments=()
while IFS= read -r metric; do
    metric=${metric#"${metric%%[![:space:]]*}"}
    metric=${metric%"${metric##*[![:space:]]}"}
    required_metric_arguments+=(--bundle-require-metric="$metric")
done < <(nonempty_path_lines "${INCIDENT_BUNDLE_REQUIRED_METRICS:-}")

source_count=0
for source in "$fixture" "${fixture_paths[0]:-}" "$bundle" "${bundle_paths[0]:-}"; do
    if [[ -n "$source" ]]; then
        source_count=$((source_count + 1))
    fi
done
if [[ "$source_count" -ne 1 ]]; then
    printf 'Provide exactly one of fixture, fixtures, bundle, or bundles.\n' >&2
    exit 2
fi

timeline_alertname=${INCIDENT_TIMELINE_ALERTNAME:-}
timeline_label_arguments=()
while IFS= read -r label; do
    timeline_label_arguments+=(--timeline-match-label="$label")
done < <(nonempty_path_lines "${INCIDENT_TIMELINE_MATCH_LABELS:-}")
if [[ -n "${INCIDENT_TIMELINE_MATCH_LABELS:-}" && -z "${timeline_label_arguments[0]:-}" ]]; then
    printf 'timeline-match-labels requires at least one NAME=VALUE pair.\n' >&2
    exit 2
fi
timeline_end=${INCIDENT_TIMELINE_END:-}
timeline_max_delay=${INCIDENT_TIMELINE_MAX_DELAY:-}
timeline_fire_by=${INCIDENT_TIMELINE_FIRE_BY:-}
timeline_quiet_through=${INCIDENT_TIMELINE_QUIET_THROUGH:-}
timeline_resolve_by=${INCIDENT_TIMELINE_RESOLVE_BY:-}
timeline_max_refires=${INCIDENT_TIMELINE_MAX_REFIRES:-}
timeline_max_firing_instances=${INCIDENT_TIMELINE_MAX_FIRING_INSTANCES:-}
timeline_fixture=${INCIDENT_TIMELINE_FIXTURE:-}
timeline_bundle=${INCIDENT_TIMELINE_BUNDLE:-}
timeline_policy=${INCIDENT_TIMELINE_POLICY:-}
bundle_mode=0
if [[ -n "$bundle" || -n "${bundle_paths[0]:-}" ]]; then
    bundle_mode=1
fi
archive_working_inputs=$(boolean_input archive-working-inputs "${INCIDENT_ARCHIVE_WORKING_INPUTS-false}")
if [[ "$archive_working_inputs" == true && ( "$bundle_mode" == 1 || -n "$fixture_ref" ) ]]; then
    printf 'archive-working-inputs requires working-tree fixture or fixtures with fixture-ref omitted.\n' >&2
    exit 2
fi
if [[ "$bundle_mode" -eq 0 && -n "$bundle_max_gap" ]]; then
    printf 'bundle-max-gap requires bundle or bundles.\n' >&2
    exit 2
fi
if [[ "$bundle_mode" -eq 0 && -n "${required_metric_arguments[0]:-}" ]]; then
    printf 'bundle-required-metrics requires bundle or bundles.\n' >&2
    exit 2
fi
if [[ -n "$bundle_coverage_policy" ]]; then
    if [[ "$bundle_mode" -eq 0 ]]; then
        printf 'bundle-coverage-policy requires bundle or bundles.\n' >&2
        exit 2
    fi
    if [[ -n "$bundle_max_gap" || -n "${required_metric_arguments[0]:-}" ]]; then
        printf 'Provide bundle-coverage-policy or individual bundle coverage inputs.\n' >&2
        exit 2
    fi
fi
bundle_coverage_enabled=0
if [[ -n "$bundle_coverage_policy" || -n "$bundle_max_gap" || -n "${required_metric_arguments[0]:-}" ]]; then
    bundle_coverage_enabled=1
fi

timeline_mode=disabled
if [[ -n "$timeline_policy" ]]; then
    timeline_mode=policy
fi
if [[ -n "$timeline_alertname" || -n "${timeline_label_arguments[0]:-}" || -n "$timeline_end" ||
      -n "$timeline_max_delay" || -n "$timeline_fire_by" || -n "$timeline_quiet_through" ||
      -n "$timeline_resolve_by" || -n "$timeline_max_refires" || -n "$timeline_max_firing_instances" ||
      -n "$timeline_fixture" || -n "$timeline_bundle" ]]; then
    if [[ "$timeline_mode" == policy ]]; then
        printf 'Provide timeline-policy or individual timeline inputs.\n' >&2
        exit 2
    fi
    if [[ "$bundle_mode" -eq 1 && -n "$timeline_fixture" ]]; then
        printf 'timeline-fixture requires fixture or fixtures.\n' >&2
        exit 2
    fi
    if [[ "$bundle_mode" -eq 0 && -n "$timeline_bundle" ]]; then
        printf 'timeline-bundle requires bundle or bundles.\n' >&2
        exit 2
    fi
    if [[ ! "$timeline_alertname" =~ [^[:space:]] || ! "$timeline_end" =~ [^[:space:]] ||
          ( ! "$timeline_max_delay" =~ [^[:space:]] && ! "$timeline_fire_by" =~ [^[:space:]] &&
            ! "$timeline_quiet_through" =~ [^[:space:]] && ! "$timeline_resolve_by" =~ [^[:space:]] &&
            ! "$timeline_max_refires" =~ [^[:space:]] && ! "$timeline_max_firing_instances" =~ [^[:space:]] ) ]]; then
        printf 'Provide timeline-alertname, timeline-end, and at least one of timeline-max-delay, timeline-fire-by, timeline-quiet-through, timeline-resolve-by, timeline-max-refires or timeline-max-firing-instances.\n' >&2
        exit 2
    fi
    timeline_mode=single
fi

if [[ "$bundle_mode" -eq 1 ]]; then
    if [[ -n "$fixture_ref" || -n "$capture_summaries" ]]; then
        printf 'fixture-ref and capture-summaries require fixture or fixtures.\n' >&2
        exit 2
    fi
    if [[ -n "$bundle" ]]; then
        bundle_paths+=("$bundle")
    fi
    comparison_arguments=(compare-bundle --bundle-ref="$INCIDENT_BEFORE_REF" --after-ref="$INCIDENT_AFTER_REF")
    if [[ -n "$bundle_max_gap" ]]; then
        comparison_arguments+=(--bundle-max-gap="$bundle_max_gap")
    fi
    if [[ -n "${required_metric_arguments[0]:-}" ]]; then
        comparison_arguments+=("${required_metric_arguments[@]}")
    fi
    if [[ -n "$bundle_coverage_policy" ]]; then
        comparison_arguments+=(--bundle-coverage-policy="$bundle_coverage_policy")
    fi
    input_paths=("${bundle_paths[@]}")
else
    if [[ -n "$fixture" ]]; then
        fixture_paths+=("$fixture")
    fi
    comparison_arguments=(compare --before-ref="$INCIDENT_BEFORE_REF" --after-ref="$INCIDENT_AFTER_REF")
    input_paths=("${fixture_paths[@]}")
    if [[ -n "$fixture_ref" ]]; then
        comparison_arguments+=(--fixture-ref="$fixture_ref")
    else
        comparison_arguments+=(--fixture-inputs-sha256=record)
        for fixture_path in "${fixture_paths[@]}"; do
            if [[ ! -f "$fixture_path" ]]; then
                printf 'Incident fixture file not found: %q\n' "$fixture_path" >&2
                exit 2
            fi
        done
    fi

    summary_paths=()
    while IFS= read -r summary_path; do
        summary_paths+=("$summary_path")
    done < <(nonempty_path_lines "$capture_summaries")
    if [[ -n "${summary_paths[0]:-}" ]]; then
        if [[ "${#summary_paths[@]}" -ne "${#fixture_paths[@]}" ]]; then
            printf 'Provide one capture summary path per fixture.\n' >&2
            exit 2
        fi
        for summary_path in "${summary_paths[@]}"; do
            if [[ -z "$fixture_ref" && ! -f "$summary_path" ]]; then
                printf 'Capture summary file not found: %q\n' "$summary_path" >&2
                exit 2
            fi
            comparison_arguments+=(--capture-summary="$summary_path")
        done
    fi
fi

if [[ "$timeline_mode" == policy ]]; then
    comparison_arguments+=(--timeline-policy="$timeline_policy")
elif [[ "$timeline_mode" == single ]]; then
    comparison_arguments+=(--timeline-alertname="$timeline_alertname" --timeline-end="$timeline_end")
    comparison_arguments+=("${timeline_label_arguments[@]}")
    if [[ -n "$timeline_max_delay" ]]; then
        comparison_arguments+=(--timeline-max-delay="$timeline_max_delay")
    fi
    if [[ -n "$timeline_fire_by" ]]; then
        comparison_arguments+=(--timeline-fire-by="$timeline_fire_by")
    fi
    if [[ -n "$timeline_quiet_through" ]]; then
        comparison_arguments+=(--timeline-quiet-through="$timeline_quiet_through")
    fi
    if [[ -n "$timeline_resolve_by" ]]; then
        comparison_arguments+=(--timeline-resolve-by="$timeline_resolve_by")
    fi
    if [[ -n "$timeline_max_refires" ]]; then
        comparison_arguments+=(--timeline-max-refires="$timeline_max_refires")
    fi
    if [[ -n "$timeline_max_firing_instances" ]]; then
        comparison_arguments+=(--timeline-max-firing-instances="$timeline_max_firing_instances")
    fi
    if [[ -n "$timeline_fixture" ]]; then
        comparison_arguments+=(--timeline-fixture="$timeline_fixture")
    elif [[ -n "$timeline_bundle" ]]; then
        comparison_arguments+=(--timeline-bundle="$timeline_bundle")
    fi
fi

rule_arguments=()
while IFS= read -r rule; do
    rule_arguments+=(--rule-file="$rule")
done < <(nonempty_path_lines "${INCIDENT_RULE_FILES:-}")
before_rule_arguments=()
while IFS= read -r rule; do
    before_rule_arguments+=(--before-rule-file="$rule")
done < <(nonempty_path_lines "${INCIDENT_BEFORE_RULE_FILES:-}")
after_rule_arguments=()
while IFS= read -r rule; do
    after_rule_arguments+=(--after-rule-file="$rule")
done < <(nonempty_path_lines "${INCIDENT_AFTER_RULE_FILES:-}")

if [[ -n "${before_rule_arguments[0]:-}" || -n "${after_rule_arguments[0]:-}" ]]; then
    if [[ -n "${rule_arguments[0]:-}" ]]; then
        printf 'Provide either rule-files or both before-rule-files and after-rule-files.\n' >&2
        exit 2
    fi
    if [[ -z "${before_rule_arguments[0]:-}" || -z "${after_rule_arguments[0]:-}" ]]; then
        printf 'Provide at least one path in both before-rule-files and after-rule-files.\n' >&2
        exit 2
    fi
    rule_arguments=("${before_rule_arguments[@]}" "${after_rule_arguments[@]}")
elif [[ -z "${rule_arguments[0]:-}" ]]; then
    printf 'Provide either rule-files or both before-rule-files and after-rule-files.\n' >&2
    exit 2
fi

gate=${INCIDENT_GATE-strict}
case "$gate" in
    strict|regressions) ;;
    *)
        printf 'gate must be strict or regressions.\n' >&2
        exit 2
        ;;
esac

alert_coverage=${INCIDENT_ALERT_COVERAGE:-}
case "$alert_coverage" in
    '') ;;
    referenced|all|positive) comparison_arguments+=(--alert-coverage="$alert_coverage") ;;
    *)
        printf 'alert-coverage must be referenced, all or positive.\n' >&2
        exit 2
        ;;
esac

annotations=$(boolean_input annotations "${INCIDENT_ANNOTATIONS-true}")

runner_temp=${RUNNER_TEMP:-${TMPDIR:-/tmp}}
work_dir=$(mktemp -d "$runner_temp/incident-promtool.XXXXXXXX")
trap 'rm -rf -- "$work_dir"' EXIT

python=python3
case "$INCIDENT_RULE_FORMAT" in
    prometheus|kubernetes) ;;
    *)
        printf 'rule-format must be prometheus or kubernetes.\n' >&2
        exit 2
        ;;
esac
if [[ "$INCIDENT_RULE_FORMAT" == kubernetes || -n "$alert_coverage" ]]; then
    python3 -m venv "$work_dir/venv"
    python="$work_dir/venv/bin/python"
    "$python" -m pip install --disable-pip-version-check 'PyYAML==6.0.3'
fi

promtool="$INCIDENT_PROMTOOL_PATH"
if [[ -z "$promtool" ]]; then
    bash "$INCIDENT_ACTION_PATH/scripts/install-promtool.sh" 3.11.0 "$work_dir"
    promtool="$work_dir/promtool"
fi

report_dir=$(mktemp -d "$runner_temp/incident-review.XXXXXXXX")
report="$report_dir/review.md"
json_report="$report_dir/review.json"
junit_report="$report_dir/review.xml"
inputs_archive=
status=0
replay_arguments=(
    "${comparison_arguments[@]}" --rule-format="$INCIDENT_RULE_FORMAT" --gate="$gate"
    "${rule_arguments[@]}" -- "${input_paths[@]}"
)
command_token=$(python3 -c 'import secrets; print(secrets.token_hex(16))')
# Prevent diagnostic text from repository content from being read as runner commands.
printf '::stop-commands::%s\n' "$command_token"
"$python" "$INCIDENT_ACTION_PATH/incident_to_promtool.py" "${replay_arguments[0]}" \
    --promtool="$promtool" --json-report "$json_report" --junit-report "$junit_report" \
    "${replay_arguments[@]:1}" > "$report" || status=$?
if [[ "$status" -le 1 && "$archive_working_inputs" == true && -s "$report" && -s "$json_report" && -s "$junit_report" ]]; then
    inputs_archive="$report_dir/working-inputs.zip"
    if ! "$python" "$INCIDENT_ACTION_PATH/incident_to_promtool.py" pack-inputs "$json_report" --output "$inputs_archive" ||
        [[ ! -s "$inputs_archive" ]]; then
        printf 'Could not archive the working inputs for this comparison.\n' >&2
        status=2
    fi
fi
printf '::%s::\n' "$command_token"

if [[ "$status" -le 1 ]]; then
    if [[ -s "$report" && -s "$json_report" && -s "$junit_report" ]] &&
        "$python" -I "$INCIDENT_ACTION_PATH/scripts/replay_summary.py" \
            "$report" "$json_report" "$junit_report" "$timeline_mode" "$bundle_coverage_enabled" "$alert_coverage" \
            "$annotations" "$inputs_archive" \
            "${replay_arguments[@]}"; then
        exit "$status"
    fi
    printf 'Could not read complete Markdown, JSON, and JUnit XML comparison reports.\n' >&2
    status=2
fi

rm -rf -- "$report_dir"
exit "$status"
