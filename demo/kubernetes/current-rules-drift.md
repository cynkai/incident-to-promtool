## Current rule files for <code>PaymentErrorsHigh 2m</code>

**Failed** for <code>--expect candidate</code>. Current state <code>drifted</code>.
At least one file slot differs from both archived versions.

Review the highlighted slots. Use `--diff --rule-format kubernetes` with the same `--against` manifest paths to see the changes from the extracted native rules to the candidate.

Each current SHA-256 prefix identifies the exact native rule YAML bytes generated from a local Kubernetes `PrometheusRule`. Document and list item numbers start at 1.

| Slot | Manifest and PrometheusRule | Matches | Baseline | Current | Candidate |
| ---: | --- | --- | --- | --- | --- |
| 1 | <code>kubernetes-review/edited.yml</code><br>document 1, item 2<br><code>monitoring/payment-alerts</code> | **neither** | <code>2ab4b8147abc</code> | <code>d57ca8f54ce3</code> | <code>d2a1d8e4c768</code> |
