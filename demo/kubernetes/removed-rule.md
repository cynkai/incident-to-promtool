## Current rule files for <code>PaymentErrorsHigh 2m</code>

**Failed** for <code>--expect candidate</code>. Current state <code>drifted</code>.
The supplied manifests contain no `PrometheusRule` resources.

Manifests without a `PrometheusRule`

- <code>kubernetes-review/removed.yml</code>

Use `--diff --rule-format kubernetes` with the same `--against` paths to create a patch. Applying it in an empty directory restores the candidate's native `rules-N.yml` files.

The archived SHA-256 prefixes identify the native rule files in replay order.

| Slot | Manifest and PrometheusRule | Matches | Baseline | Current | Candidate |
| ---: | --- | --- | --- | --- | --- |
| 1 | No current PrometheusRule | **neither** | <code>2ab4b8147abc</code> | Absent | <code>d2a1d8e4c768</code> |
