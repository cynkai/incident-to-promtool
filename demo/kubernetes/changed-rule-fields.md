## Current rule files for <code>PaymentErrorsHigh 2m</code>

**Failed** for <code>--expect candidate</code>. Current state <code>drifted</code>.
At least one file slot differs from both archived versions.

Review the highlighted slots. Use `--diff --rule-format kubernetes` with the same `--against` manifest paths to see the changes from the extracted native rules to the candidate.

### Rule name counts

Alert and recording rule name counts match the archived <code>candidate</code> across all rule slots.

### Rule fields

Compared with the archived <code>candidate</code>. A unique match has one rule on each side with the same group, type and name. Compared fields include `expr` and `labels` for all rules, plus `for`, `keep_firing_for` and `annotations` for alerts. Rules inherit their group's configured labels. A rule label overrides the group value for the same key.

| Group | Rule type | Name | Field | Archived value | Current value |
| --- | --- | --- | --- | --- | --- |
| <code>payment</code> | Alert | <code>PaymentErrorsHigh</code> | <code>expr</code> | <code>sum(rate(payment&#95;http&#95;requests&#95;total{code="500"}&#91;2m&#93;)) &#62; 1</code> | <code>sum(rate(payment&#95;http&#95;requests&#95;total{code="500"}&#91;2m&#93;)) &#62; 2</code> |
| <code>payment</code> | Alert | <code>PaymentErrorsHigh</code> | <code>for</code> | <code>2m</code> | <code>4m</code> |

### Rule files by slot

Each current SHA-256 prefix identifies the exact native rule YAML bytes generated from a local Kubernetes `PrometheusRule`. Document and list item numbers start at 1.

| Slot | Manifest and PrometheusRule | Matches | Baseline | Current | Candidate |
| ---: | --- | --- | --- | --- | --- |
| 1 | <code>kubernetes-review/named-rules/changed-fields.yml</code><br>document 1, item 1<br><code>monitoring/payment-request-series</code> | both | <code>4b9909665666</code> | <code>4b9909665666</code> | <code>4b9909665666</code> |
| 2 | <code>kubernetes-review/named-rules/changed-fields.yml</code><br>document 1, item 2<br><code>monitoring/payment-alerts</code> | **neither** | <code>2ab4b8147abc</code> | <code>0575ceb6f0a1</code> | <code>d2a1d8e4c768</code> |
| 3 | <code>kubernetes-review/named-rules/changed-fields.yml</code><br>document 1, item 3<br><code>monitoring/payment-error-series</code> | both | <code>68f75f090fa3</code> | <code>68f75f090fa3</code> | <code>68f75f090fa3</code> |
