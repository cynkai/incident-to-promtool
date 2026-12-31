# Check rendered Kubernetes rules

Compare a Helm or Kustomize render with the rules you tested.

- [Verify a rendered PrometheusRule](#verify-a-rendered-prometheusrule)
- [Find the alert missing from a deployment](#find-the-alert-missing-from-a-deployment)
- [Explain a change to an alert](#explain-a-change-to-an-alert)
- [Check the labels and annotations of a firing alert](#check-the-labels-and-annotations-of-a-firing-alert)

## Verify a rendered PrometheusRule

In the payment example, reducing `PaymentErrorsHigh`'s `for` from 6m to 2m makes it fire at 5m30s, within the 7m deadline. A reviewer can check that a later Helm or Kustomize render still contains the tested rule. Run the example from a clone with `promtool` available.

```sh
python3 -m pip install '.[kubernetes]'
incident-to-promtool demo/demo.json --matrix demo/incident.matrix.json --output payment.test.yml
incident-to-promtool compare-candidates payment.test.yml --rule-format kubernetes \
  --before demo/kubernetes/before.yml --candidate 'PaymentErrorsHigh 2m' demo/kubernetes/after.yml \
  --timeline-alertname PaymentErrorsHigh --timeline-end 10m --timeline-fire-by 7m \
  --export-passing passing-rules.zip --include-baseline --include-evidence
incident-to-promtool export-candidate passing-rules.zip --check-current --expect candidate \
  --rule-format kubernetes --against demo/kubernetes/after.yml
```

Use the same render command for the initial review and the deployment check. For example, if you deploy with `kustomize build`, give its output to `compare-candidates` for both revisions, then check a fresh render with `--against`. Kustomize can reorder keys inside `spec.groups`, which changes the generated rule bytes even when the alert behaves the same.

Supply the manifests in replay order. Each extracted `PrometheusRule` occupies one slot. The report gives its source file, document number, list item when applicable, and the resource name and namespace when present. The hash covers the native rule YAML produced by the same converter used during replay. A new `metadata.resourceVersion` leaves that hash unchanged. A change to a rule's `for` changes it.

Use the same archive in CI after rendering the manifests.

```yaml
- name: Check rendered payment alert
  uses: cynkai/incident-to-promtool/check-current@v0.25.0
  with:
    archive: review/passing-rules.zip
    rules: rendered/payment.yaml
    rule-format: kubernetes
    expect: candidate
```

For Kubernetes manifests, name counts or rule field comparisons, the action uses PyYAML 6 from the runner's Python environment when available and installs it in a temporary virtual environment when needed. To run the example in your fork, choose `kubernetes` in **Payment replay demo → Run workflow**. The `payment-kubernetes-review` artifact includes three renders of the same deployment.

| Contents of the rendered deployment | Result with `--expect candidate` |
| --- | --- |
| Payment alert with updated `metadata.resourceVersion` | `candidate` (exit 0) |
| Payment alert edited from `for: 2m` to `4m` | `drifted` (exit 1) |
| Only the payment ConfigMap remains | `drifted` (exit 1), with every current rule slot marked absent |

If the render drops every `PrometheusRule`, the JSON report lists the inspected files in `manifests_without_rules`. The archive preserves the tested native rule files. From the extracted demo artifact, recreate them in a new directory and inspect the alert that disappeared.

```sh
incident-to-promtool export-candidate passing-rules.zip --diff \
  --rule-format kubernetes --against removed.yml > restore.patch
git init -q restored
git -C restored apply ../restore.patch
cat restored/rules-1.yml
```

A Kubernetes `v1/List` or `PrometheusRuleList` with `items: []` supplies zero rule slots. A `PrometheusRule` with `spec.groups: []` still occupies one. A wholly blank render, an unreadable file or an invalid rule or list returns exit 2. [Removed rule report](../demo/kubernetes/removed-rule.md) · [Edited rule report](../demo/kubernetes/current-rules-drift.md) · [Run the demo](https://github.com/cynkai/incident-to-promtool/actions/workflows/payment-demo.yml)

## Find the alert missing from a deployment

The payment example deploys a recording rule, the `PaymentErrorsHigh` alert, and a second recording rule. Removing the middle resource shifts the last file into its place. Add `--compare-rule-names candidate` to see that the alert went from one occurrence to zero while both recording rules are still present. [Example report](../demo/kubernetes/missing-alert-name.md)

From the `named-rules/` directory of the Kubernetes demo artifact, run the following command. The name comparison uses PyYAML 6. For native rule files you can install the `review` extra with `python3 -m pip install '.[review]'` from a clone. The `kubernetes` extra also supplies the parser.

```sh
incident-to-promtool export-candidate passing-rules.zip --check-current \
  --rule-format kubernetes --against without-payment.yml \
  --expect candidate --compare-rule-names candidate
```

In `check-current` on GitHub Actions, set `compare-rule-names: candidate` to include the same table in the job summary. Choose `baseline` to compare names with the pre-change rules. Names are counted across all supplied files and groups, separately for alerting and recording rules. A count of two falling to one is visible even when the name still exists. The exit code continues to follow the exact file check with `--expect`, so changing only a rule expression can produce `drifted` with matching names.

## Explain a change to an alert

In the payment demo, `PaymentErrorsHigh` is still present, but the rendered rule raises the threshold from more than one to more than two HTTP 500 responses per second and extends `for` from `2m` to `4m`. On the same ten-minute incident, the reviewed rule first fires at **5m30s**. The edited rule stays quiet throughout the replay and misses the **7m** deadline. [Changed rule fields](../demo/kubernetes/changed-rule-fields.md) · [Replay timeline](../demo/kubernetes/field-change-replay.md)

Run this from `named-rules/` in the Kubernetes demo artifact to see the reviewed and current values side by side.

```sh
incident-to-promtool export-candidate passing-rules.zip --check-current \
  --rule-format kubernetes --against changed-fields.yml \
  --expect candidate --compare-rule-fields candidate
```

Use `compare-rule-fields: candidate` in the GitHub Action, or choose `baseline` to inspect changes since the original replay. This option also works with native files and the `review` extra. It compares expressions and configured labels for alerting and recording rules, plus `for`, `keep_firing_for` and annotations for alerts. Each rule is matched across files by its group, kind and name. If that identity is missing or repeated on either side, the report lists both counts. Use `--format json` for the full values in `rule_fields.changes` and the identities in `rule_fields.unpaired`. The file hashes and `--expect` still determine the exit code.

## Check the labels and annotations of a firing alert

In `changed-metadata.yml`, the payment alert still fires at **5m30s** and meets its **7m** deadline. At 7m the incident test expects `severity="page"` and a summary. The edited rule emits `severity="warning"` and a runbook URL. The timing check passes, but only one of the two alert checkpoints passes. [See the three changed keys](../demo/kubernetes/changed-rule-metadata.md)

```sh
incident-to-promtool export-candidate passing-rules.zip --check-current \
  --rule-format kubernetes --against changed-metadata.yml \
  --expect candidate --compare-rule-fields candidate
```

Run this in the same `named-rules/` directory. Each label or annotation change includes its exact `key`, `reference_value` and `current_value` in JSON. A missing key appears as `null`, and a configured empty value appears as `""`. In a Kubernetes manifest these settings live under `spec.groups`. A rule inherits group labels and overrides them by key. Templates appear as configured. The demo's `metadata-replay.md` shows the labels and annotations observed during replay.
