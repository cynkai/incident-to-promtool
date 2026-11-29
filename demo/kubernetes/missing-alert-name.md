## Current rule files for <code>PaymentErrorsHigh 2m</code>

**Failed** for <code>--expect candidate</code>. Current state <code>drifted</code>.
At least one file slot differs from both archived versions.

Review the highlighted slots. Use `--diff --rule-format kubernetes` with the same `--against` manifest paths to see the changes from the extracted native rules to the candidate.

### Rule name counts

Expected counts come from the archived <code>candidate</code> across all rule slots.

| Change | Rule type | Name | Expected | Current |
| --- | --- | --- | ---: | ---: |
| Missing | Alert | <code>PaymentErrorsHigh</code> | 1 | 0 |

### Rule files by slot

Each current SHA-256 prefix identifies the exact native rule YAML bytes generated from a local Kubernetes `PrometheusRule`. Document and list item numbers start at 1.

| Slot | Manifest and PrometheusRule | Matches | Baseline | Current | Candidate |
| ---: | --- | --- | --- | --- | --- |
| 1 | <code>kubernetes-review/named-rules/without-payment.yml</code><br>document 1, item 1<br><code>monitoring/payment-request-series</code> | both | <code>4b9909665666</code> | <code>4b9909665666</code> | <code>4b9909665666</code> |
| 2 | <code>kubernetes-review/named-rules/without-payment.yml</code><br>document 1, item 2<br><code>monitoring/payment-error-series</code> | **neither** | <code>2ab4b8147abc</code> | <code>68f75f090fa3</code> | <code>d2a1d8e4c768</code> |
| 3 | No current PrometheusRule | **neither** | <code>68f75f090fa3</code> | Absent | <code>68f75f090fa3</code> |
