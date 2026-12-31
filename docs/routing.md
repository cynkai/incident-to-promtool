# Test Alertmanager routes

Check which receivers a page reaches, before and after a change to the Alertmanager config.

- [Try the Alertmanager routing demo](#try-the-alertmanager-routing-demo)
- [Check which Alertmanager receiver matches](#check-which-alertmanager-receiver-matches)
- [Capture alerts from a running Alertmanager](#capture-alerts-from-a-running-alertmanager)
- [Replay a Grafana webhook](#replay-a-grafana-webhook)
- [Prepare a webhook for routing tests](#prepare-a-webhook-for-routing-tests)
- [Verify the receiver on a saved webhook](#verify-the-receiver-on-a-saved-webhook)
- [Compare Alertmanager routes before merging](#compare-alertmanager-routes-before-merging)
- [Protect an on-call receiver](#protect-an-on-call-receiver)
- [Catch a removed notification integration](#catch-a-removed-notification-integration)
- [Catch a webhook redirected to a different destination](#catch-a-webhook-redirected-to-a-different-destination)
- [Catch a webhook that stops sending recovery notifications](#catch-a-webhook-that-stops-sending-recovery-notifications)
- [Catch overlapping routes to the same receiver](#catch-overlapping-routes-to-the-same-receiver)
- [Check several routing conditions in one replay](#check-several-routing-conditions-in-one-replay)
- [Run the receiver check on pull requests](#run-the-receiver-check-on-pull-requests)
- [Publish routing results as JUnit](#publish-routing-results-as-junit)

## Try the Alertmanager routing demo

Replay a payment page and a warning before changing who handles them. The examples include a lost on-call route, a webhook redirected to staging and a webhook that stops sending recovery notifications. With Python 3.10+ and Alertmanager's `amtool` on your PATH, run this from any directory. The package includes the alerts and all seven configurations. [Get amtool](https://github.com/prometheus/alertmanager/releases/tag/v0.35.1)

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install 'incident-to-promtool[routing] @ https://github.com/cynkai/incident-to-promtool/archive/refs/tags/v0.25.0.zip'
incident-to-promtool demo --routing --output-dir routing-replay
```

| Proposed edit | Matched page receivers | Check | Result |
| --- | --- | --- | --- |
| Stop routing after the audit copy | `payments-audit` | Keep `payments-oncall` | Fail |
| Remove the audit copy | `payments-oncall` | Keep `payments-oncall` | Pass |
| Remove the on-call notification webhook | `payments-oncall` | Keep configured integrations | Fail |
| Redirect the on-call webhook to staging | `payments-oncall` | Keep the existing webhook destination | Fail |
| Set the on-call webhook to `send_resolved: false` | `payments-oncall` | Keep recovery notifications on the existing destination | Fail |
| Add an overlapping cluster route | `payments-oncall` twice | Catch increased duplicate matches | Fail |
| Remove the webhook and add the overlapping route | `payments-oncall` twice | Check integrations and duplicate matches together | Fail both checks |

The warning still matches `payments-triage` once in every comparison. The demo exits **0** when it reproduces the expected results. Omit `--output-dir` for a terminal-only review. To keep the files, choose a new directory. It will contain the captures and configs, `review.md`, and JSON and JUnit reports for each edit.

To try a change yourself, edit `stop.yml` in the exported directory and rerun the same gate. With the original file, this exits **1**. Setting `continue: true` on the audit route lets the page reach on-call and the check exits **0**.

```sh
cd routing-replay
incident-to-promtool compare-routing page.webhook.json warning.webhook.json \
  --before baseline.yml --after stop.yml \
  --fail-on protected-removal --protect-receiver payments-oncall
```

To try it on GitHub, select **routing** in the **Payment replay demo** workflow. Its job summary shows the receiver changes, and the `payment-routing-replay` artifact contains the same files. [Open the workflow](https://github.com/cynkai/incident-to-promtool/actions/workflows/payment-demo.yml) · [Capture alerts from your Alertmanager](#capture-alerts-from-a-running-alertmanager) · [Use the check on your own PRs](#run-the-receiver-check-on-pull-requests)

Open `combined.json` or `combined.junit.xml` to see both failures on the payment page. To investigate each edit separately, open `webhook-lost.json` or `duplicate-match.json`. [Run both checks together](#check-several-routing-conditions-in-one-replay)

## Check which Alertmanager receiver matches

Run this from a clone with `amtool` (from the Alertmanager release you use) on your `PATH`. The example replays the labels of a saved payment webhook against a local routing configuration. [Sample webhook](../demo/alertmanager.webhook.json) · [Routing configuration](../demo/payment-routing.yml)

```sh
python3 -m pip install '.[routing]'
incident-to-promtool check-routing demo/alertmanager.webhook.json \
  --config demo/payment-routing.yml --expect-receiver payments-oncall
```

To test a routing change on a pull request, supply your own webhook, proposed Alertmanager YAML and expected receiver. For routes that use `continue: true`, repeat `--expect-receiver` for every intended receiver. Each alert must match exactly that set. Exit code **0** means all alerts matched, **1** means at least one matched a different set, and **2** means the check could not run or write its report. Add `--format json` for per-alert labels, selected receivers and verdicts, or `--amtool PATH` to select a binary.

The Kubernetes payment demo also exercises a **rule** change against the *same* routing configuration. Two `promtool test rules` checks confirm the labels and annotations at 7m on the recorded samples. The demo then passes those labels, including `alertname`, to `amtool`.

| Payment rule | First firing | Severity at 7m | Selected receiver | Expected `payments-oncall` |
| --- | --- | --- | --- | --- |
| Reviewed | 5m30s | `page` | `payments-oncall` | Pass |
| Edited | 5m30s | `warning` | `payments-triage` | Fail |

Select `kubernetes` in the **Payment replay demo** workflow. From `named-rules/routing/` in the extracted `payment-kubernetes-review` artifact, rerun both label checks and the two receiver checks. The last command exits **1**. [Open the workflow](https://github.com/cynkai/incident-to-promtool/actions/workflows/payment-demo.yml)

```sh
promtool test rules reviewed-7m.test.yml edited-7m.test.yml
incident-to-promtool check-routing reviewed.webhook.json --config alertmanager.yml --expect-receiver payments-oncall
incident-to-promtool check-routing edited.webhook.json --config alertmanager.yml --expect-receiver payments-oncall
```

The check uses each alert's own labels, including any external labels present in the webhook. It compares `amtool`'s results against your `--expect-receiver` values. To check the webhook's recorded `receiver`, verify it during capture preparation. Silences, inhibition, mute or active time intervals and notification delivery take effect separately in a running Alertmanager. [Verify a saved delivery](#verify-the-receiver-on-a-saved-webhook)

Use a complete webhook with at least one alert. A positive `truncatedAlerts` count means the capture omitted alerts and the check exits **2**. Configured receiver names containing commas or line breaks also produce an input error because `amtool config routes test` prints receiver names as a single comma-separated line.

## Capture alerts from a running Alertmanager

You can start a PR regression test with the alerts already in Alertmanager, even if you have never saved a notification webhook. From your configuration repository, query your instance and create a labels-only fixture. Set `ALERTMANAGER_URL` to your instance, use the configuration it currently runs, and keep the labels your routes use.

```sh
mkdir -p incidents
amtool --alertmanager.url="${ALERTMANAGER_URL:-http://localhost:9093}" --no-version-check alert query -o json |
  incident-to-promtool prepare-routing-capture - --input-format alertmanager-api \
    --verify-api-receivers alertmanager.yml --keep-label alertname --keep-label severity \
    --output incidents/active-alerts.json
```

The query reads a snapshot of active alerts and excludes silenced, inhibited and unprocessed alerts by default. You can also replace `-` with the path to a saved JSON array from `GET /api/v2/alerts`. An unfiltered API request includes those other states. All later checks run locally on the saved snapshot. [Alertmanager API v2](https://github.com/prometheus/alertmanager/blob/v0.35.1/api/v2/openapi.yaml)

`--verify-api-receivers` checks that your local configuration selects the distinct receiver names recorded for each alert. It also checks that your label selection preserves those matches. These names describe routing decisions. Delivery depends on the running notification pipeline. Add `--verify-match-counts` to preserve local route-match counts when dropping labels, or add `--verify-config proposed.yml` if a proposed route uses additional labels. Both configurations then check the selection on the original snapshot.

To import labels alone, omit the verification options. API input must be a nonempty array of alerts with string-valued `labels` objects. Receiver verification also requires a nonempty `receivers` list with names on every alert. The fixture keeps the original alert order and repeated alerts. By default all label values are copied verbatim. Review them before committing. The command exits **0** on success, **1** for a receiver or projection mismatch, and **2** for an invalid input, including an empty query result. Without `--input-format`, the command expects an Alertmanager webhook.

Commit the prepared fixture under `incidents/` and the PR workflow can use it to check future changes offline. [Set up the multi-gate GitHub Action](#run-the-receiver-check-on-pull-requests)

To try the same flow locally, the routing demo exports a two-alert API response (`alerts.api.json`) alongside its prepared fixture (`api-capture.json`). From the exported directory, the following commands reproduce the fixture and replay a change that drops the payment page's on-call receiver. The final command exits **1**. The warning still reaches triage. The demo saves this comparison in `api-replay.json` and `api-replay.junit.xml`. [Get the demo files](#try-the-alertmanager-routing-demo)

```sh
incident-to-promtool prepare-routing-capture alerts.api.json --input-format alertmanager-api \
  --verify-api-receivers retire-audit.yml --keep-label alertname --keep-label severity \
  --output replayed-api.json
cmp replayed-api.json api-capture.json
incident-to-promtool compare-routing replayed-api.json --before retire-audit.yml --after stop.yml \
  --fail-on protected-removal --protect-receiver payments-oncall
```

## Replay a Grafana webhook

Save the JSON body sent by a Grafana Alerting Webhook contact point. Use `--input-format grafana-webhook` for the default payload with string `"version": "1"`, integer `"truncatedAlerts": 0` and a nonempty `alerts` array. If the contact point uses a custom payload template, check that it still emits these fields and each alert's string-valued `labels`. The output is an Alertmanager v4 fixture containing only the selected labels. [Grafana's default webhook payload](https://github.com/grafana/grafana/blob/c741e02ed61391d52e60b9f931581c029662b591/docs/sources/alerting/configure-notifications/manage-contact-points/integrations/webhook-notifier.md#default-json-payload)

From the exported `routing-replay/` directory, prepare the sample notification and test the proposed route with the resulting fixture. For your own incident, substitute your saved webhook and the baseline and proposed Alertmanager configs. [Sample notification](../demo/payment-grafana.webhook.json) · [Get the routing demo files](#try-the-alertmanager-routing-demo)

```sh
incident-to-promtool prepare-routing-capture grafana.webhook.json --input-format grafana-webhook \
  --minimize-labels --verify-config retire-audit.yml --verify-config overlap.yml \
  --output replayed-grafana.json
incident-to-promtool compare-routing replayed-grafana.json \
  --before retire-audit.yml --after overlap.yml --fail-on duplicate-match-increase
```

The resulting fixture matches the demo's `grafana-capture.json`. It drops `pod` and `tenant` and retains `alertname`, `severity` and `cluster`. The comparison exits **1**. The proposed config matches the payment page to `payments-oncall` twice, up from once. Dropping `cluster` would hide the second match. The warning still matches `payments-triage` once.

`--minimize-labels` works with Grafana webhooks, Alertmanager webhooks and Alertmanager API snapshots. It uses `amtool` to preserve every alert's match count for each receiver in every supplied configuration. Supply a configuration using `--verify-config`, `--verify-webhook-receiver` for a saved Alertmanager delivery, or `--verify-api-receivers` for an Alertmanager API snapshot. The command keeps `alertname` wherever present. Repeat `--keep-label NAME` to pin additional names you need for later tests. Without minimization, `--keep-label` selects exactly the names you list.

Minimization tests groups of label names in a deterministic order. A label needed by one alert is retained wherever it appears in the capture. Other selections can reproduce the same matches for these alerts and configurations. Review the retained values before committing the fixture and rerun from the original notification when a future route uses a discarded label.

## Prepare a webhook for routing tests

A production webhook can contain incident descriptions, runbook URLs and customer identifiers. `prepare-routing-capture` emits a version 4 routing fixture containing just the labels of every alert, in the original order. It drops fields such as `annotations`, `startsAt`, `generatorURL` and the historical `receiver`. By default it preserves every label value verbatim, including any identifiers in those values. Review the labels you plan to commit.

From inside the routing demo’s `routing-replay/` directory, keep the two labels used by the payment routes and verify the result against both configurations. [Get the demo files](#try-the-alertmanager-routing-demo)

```sh
mkdir -p incidents
incident-to-promtool prepare-routing-capture page.webhook.json \
  --keep-label alertname --keep-label severity \
  --verify-config baseline.yml --verify-config retire-audit.yml \
  --output incidents/payment-page.json
```

The fixture keeps `PaymentErrorsHigh` and `page` and drops `cluster`. Each `--verify-config` uses `amtool` to check that every alert still reaches the same receiver set as its original under that configuration. To see a mismatch, rerun the example with `--keep-label alertname` as the only label selection and omit `--output`. The baseline then sends the page to `payments-triage`, so the command exits **1** and emits no fixture.

To preserve how many routes match each receiver, add `--verify-match-counts` with at least one `--verify-config`. In `overlap.yml`, dropping `cluster` changes the payment page from two matches for `payments-oncall` to one. Receiver-set verification would pass. The following command exits **1** and emits no fixture. Add `--keep-label cluster` to retain both matches and produce the fixture.

```sh
incident-to-promtool prepare-routing-capture page.webhook.json \
  --keep-label alertname --keep-label severity \
  --verify-config overlap.yml --verify-match-counts
```

Use `-` in place of the input path to read from standard input. Omit `--output` to print JSON, or give it a new file path. `--keep-label` takes an exact label name and applies to every alert. A name absent from the entire capture is an input error. Preparing a capture exits **0** on success and **2** for an invalid input, output path or routing tool. Verification uses the `routing` extra and accepts `--amtool PATH`.

In your Alertmanager configuration repository, commit the reviewed fixture under `incidents/`. The PR workflow below exercises it in the same change that adds it, alongside every capture already on the base branch. [Set up the PR workflow](#run-the-receiver-check-on-pull-requests)

## Verify the receiver on a saved webhook

An Alertmanager v4 notification records the receiver for that delivery. With `continue: true`, the same alert can also match other receivers. Before committing a fixture, use `--verify-webhook-receiver` with the configuration that ran during the incident. Every alert in the original webhook must match the recorded receiver under that configuration. The command also checks that the selected labels preserve each alert's receiver set. For an API snapshot with a receiver list per alert, use `--verify-api-receivers`. [Alertmanager webhook format](https://prometheus.io/docs/alerting/latest/configuration/#webhook_config)

From the exported `routing-replay/` directory, verify the on-call notification against `baseline.yml`. Supply the proposed configuration with `--verify-config` to ensure the selected labels reproduce its routing decisions too. [Sample on-call notification](../demo/payment-oncall-delivery.webhook.json) · [Get the routing demo files](#try-the-alertmanager-routing-demo)

```sh
incident-to-promtool prepare-routing-capture oncall-delivery.webhook.json \
  --verify-webhook-receiver baseline.yml --verify-config stop.yml \
  --keep-label alertname --keep-label severity --output replayed-delivery.json
incident-to-promtool compare-routing replayed-delivery.json --before baseline.yml --after stop.yml \
  --fail-on protected-removal --protect-receiver payments-oncall
```

Preparation exits **0**. The webhook names `payments-oncall`, and the baseline matches both `payments-audit` and `payments-oncall` for each captured alert. The comparison exits **1** because the proposed configuration stops at the audit receiver and both alerts lose on-call. If you instead supply `stop.yml` to `--verify-webhook-receiver`, preparation itself exits **1** before writing a fixture.

Use the `receiver` string as Alertmanager sent it. For example, a configured receiver named `oncall.prod` appears in the webhook JSON as `"receiver": "oncall\\.prod"`. A missing or malformed receiver exits **2**. Supply a fresh output path. The command preserves an existing fixture and only writes the new file after verification. The fixture contains the selected alert labels in the original alert order. Review any retained values before sharing it. [Alertmanager's receiver encoding](https://github.com/prometheus/alertmanager/blob/v0.35.1/template/template.go#L588-L592)

If your Git working tree already contains the proposal, set `DEPLOYED_SHA` to the locally available commit that ran during the incident. Run this from your configuration repository root. The first check reads the committed `alertmanager.yml`, and the second reads the same path with your current edits.

```sh
mkdir -p incidents
incident-to-promtool prepare-routing-capture oncall-delivery.webhook.json \
  --verify-webhook-receiver-at "$DEPLOYED_SHA" alertmanager.yml --verify-config alertmanager.yml \
  --minimize-labels --output incidents/oncall.json
```

Repeat `--verify-webhook-receiver-at REF FILE` to check another revision. Its file path is relative to the Git root. `--repo DIR` selects the local Git repository, defaulting to the current directory. Working-tree inputs such as `--verify-config FILE` still resolve from the command's working directory.

## Compare Alertmanager routes before merging

Adding an audit receiver above the payment on-call route can drop the on-call page. Alertmanager stops at the first matching sibling unless the route sets `continue: true`. Replay the same saved webhook through both configurations to see which receivers each alert gained or lost. From a clone with the `routing` extra and `amtool` installed, try the change that keeps the on-call receiver. [Original route](../demo/payment-routing.yml) · [Route with audit copy](../demo/payment-routing-audit.yml)

```sh
incident-to-promtool compare-routing demo/alertmanager.webhook.json \
  --before demo/payment-routing.yml --after demo/payment-routing-audit.yml --fail-on removal
```

The payment demo compares two alerts. The original configuration routes the page to `payments-oncall` and the warning to `payments-triage`. [Read the receiver diff for both alerts](../demo/kubernetes/payment-routing-comparison.md)

| Proposed audit route | Page gains | Page loses | Warning | Removal check |
| --- | --- | --- | --- | --- |
| Stops at audit | `payments-audit` | `payments-oncall` | Unchanged | Fail |
| Continues to the next route | `payments-audit` | None | Unchanged | Pass |

By default, **any change** to an alert's receiver set exits **1**. Use `--fail-on removal` to allow new receivers while requiring every previously matched receiver to remain. To require only specific receivers to keep their alerts, use `--fail-on protected-removal`. Use `--fail-on integration-removal` to check integration counts, or `--fail-on webhook-target-removal` to keep existing webhook destinations. Use `--fail-on resolved-webhook-loss` to keep recovery notifications on their existing webhook destinations. Use `--fail-on duplicate-match-increase` to catch more routes selecting the same receiver for one alert. All modes exit **0** when the check passes and **2** when an input, the routing engine or a report write fails. A receiver rename counts as a removal and an addition.

To read a config or capture from Git, add `--before-ref REF`, `--after-ref REF` or `--webhook-ref REF`. Paths paired with a ref are relative to the repository root. Other paths are read from the current directory, so you can compare a committed baseline against a local edit. Use `--repo DIR` for a different repository. Add `--changed-only` to show just the changed alert rows in Markdown while keeping each capture’s SHA-256 and the original alert indexes. The gate and totals still cover every alert. Use `--format json` when you need every alert row, input digest and resolved commit in a machine-readable report.

To reproduce the table, open `named-rules/routing/` in the **Payment replay demo** Kubernetes artifact. Its `captures/payments/` directory contains a page and a warning. The first command exits **1** when the page loses `payments-oncall`. The second exits **0** because both original receivers still match. [Open the workflow](https://github.com/cynkai/incident-to-promtool/actions/workflows/payment-demo.yml)

```sh
incident-to-promtool compare-routing --webhook-dir captures \
  --before alertmanager.yml --after audit-stop.yml --fail-on removal
incident-to-promtool compare-routing --webhook-dir captures \
  --before alertmanager.yml --after audit-continue.yml --fail-on removal
```

Point `--webhook-dir` at a directory dedicated to captured webhooks. It selects regular `.json` files recursively in bytewise path order, including names ending in `.JSON`, and skips symlinks and `.git` directories. An empty selection or a malformed capture exits **2** without a partial report. The JSON report records the directory path, file count and, with `--webhook-ref`, the resolved commit in `webhook_directory`. Each entry in `webhooks` includes its own path and SHA-256.

To review a PR that adds its first capture or edits an existing one, supply both Git revisions for the capture directory. This example compares the proposed branch (`HEAD`) with its target (`main`).

```sh
incident-to-promtool compare-routing --webhook-dir incidents \
  --webhook-ref main --include-webhook-ref HEAD \
  --before alertmanager.yml --before-ref main \
  --after alertmanager.yml --after-ref HEAD
```

Both configurations receive every base capture, followed by new or edited captures from the head commit. An edit at the same path exercises both versions. Identical bytes at the same path run once. A capture deleted by the PR still runs from the base commit, and the directory can first appear in the PR. Omit `--include-webhook-ref` to replay only the base revision’s captures.

## Protect an on-call receiver

Suppose a payment page currently matches both `payments-oncall` and `payments-audit`. To check that the team can retire the audit copy and still receive the page, run this from a clone with the `routing` extra and `amtool` installed. The report shows the audit receiver was removed and the command exits **0**.

```sh
incident-to-promtool compare-routing demo/alertmanager.webhook.json \
  --before demo/payment-routing-audit.yml --after demo/payment-routing.yml \
  --fail-on protected-removal --protect-receiver payments-oncall
```

The Kubernetes demo also tries the opposite edit. Both edits remove one receiver from the same page.

| Proposed change | Page receivers after the edit | Pages that lost a protected receiver | Exit |
| --- | --- | ---: | ---: |
| Retire the audit copy | `payments-oncall` | 0 | 0 |
| Stop routing after the audit copy | `payments-audit` | 1 | 1 |

Repeat `--protect-receiver` for each exact receiver name. Each name must match at least one alert in the baseline replay. If a name is misspelled or the captures never exercised its route, the command exits **2** and identifies the missing coverage. A protected receiver must keep each alert it previously matched, even if it still matches other alerts. The JSON lists all receiver changes and the protected names lost by each alert. [Run the payment demo](https://github.com/cynkai/incident-to-promtool/actions/workflows/payment-demo.yml)

## Catch a removed notification integration

Suppose a PR keeps the `payments-oncall` route but deletes its only notification webhook. The receiver still matches the payment page. From inside the demo’s exported `routing-replay/` directory, replay the captured page and warning against both configurations. The check runs locally without sending a notification. [Get the demo files](#try-the-alertmanager-routing-demo) · [Baseline receiver configuration](../demo/payment-routing-webhook.yml) · [Proposed configuration](../demo/payment-routing.yml)

```sh
incident-to-promtool compare-routing page.webhook.json warning.webhook.json \
  --before with-webhook.yml --after retire-audit.yml \
  --fail-on integration-removal
```

| Captured alert | Receiver in both configs | Integration change | Result |
| --- | --- | --- | --- |
| Payment page | `payments-oncall` | `webhook_configs` goes from 1 entry to 0 | Fail |
| Payment warning | `payments-triage` | None | Pass |

The command exits **1**. Swap the config paths to test adding the webhook back. Both alerts pass and the command exits **0**.

The gate checks the receiver set for each captured alert. Losing a previously matched receiver fails the alert. For each receiver that still matches, the gate also checks the number of entries in each integration list, such as `webhook_configs` or `pagerduty_configs`. A drop in any one type fails even if another type gains an entry. Replacing a URL or credential while keeping the same counts passes. The report identifies each reduction by receiver, integration type and counts.

## Catch a webhook redirected to a different destination

A PR redirects the payment webhook to staging. The page still selects `payments-oncall`, and the receiver still has one webhook. From the exported `routing-replay/` directory, run both checks on the same alerts. [Get the demo files](#try-the-alertmanager-routing-demo)

```sh
incident-to-promtool compare-routing page.webhook.json warning.webhook.json \
  --before with-webhook.yml --after replaced-webhook.yml \
  --fail-on integration-removal --fail-on webhook-target-removal --changed-only
```

The integration count check passes. The command exits **1** because the target check found that the page lost its original destination. The warning still passes. Open `webhook-replaced.json` or `webhook-replaced.junit.xml` for the result. The evidence gives the receiver name, the two totals (one before and one after) and the number of missing baseline entries (one). The reports omit the values of the webhook’s `url` and `url_file` fields.

For each receiver an alert previously matched, the check compares the configured `url` or `url_file` values in its `webhook_configs`. Reordering entries or adding a destination passes. Replacing an entry, removing one copy of a repeated target, or routing the alert away from a receiver with webhooks fails. Each value is compared as written after YAML decoding. A file reference and a literal URL are distinct. Changing the contents of a referenced file or HTTP authentication alone is outside this check. Replay runs offline.

## Catch a webhook that stops sending recovery notifications

The payment webhook can still page the on-call team when an incident starts, yet leave the team waiting for a recovery message after it ends. In the demo, the only edit is `send_resolved: false` on the existing webhook. From the exported `routing-replay/` directory, run both checks. [Get the demo files](#try-the-alertmanager-routing-demo)

```sh
incident-to-promtool compare-routing page.webhook.json warning.webhook.json \
  --before with-webhook.yml --after firing-only.yml \
  --fail-on webhook-target-removal --fail-on resolved-webhook-loss --changed-only
```

The destination check passes. The recovery check fails for the payment page because the number of webhook entries configured to send resolved notifications to its original destination fell from one to zero. The warning still passes. The command exits **1** and the demo exports `resolved-webhook-lost.json` and `resolved-webhook-lost.junit.xml`.

For each captured alert, the check follows its baseline receivers and compares destinations configured to send resolved notifications. It counts repeated entries separately. Turning recovery on for another destination still leaves a loss at the original one. In Alertmanager 0.28.1 and 0.35.1, omitting the webhook’s `send_resolved` field enables recovery notifications. Setting it to `false` or explicitly to `null` disables them. When a mapping uses an anchor with `<<`, the routing checks apply it in source order, as Alertmanager does. A firing capture is enough to check the configuration. Replay runs offline and reports receiver names and counts.

## Catch overlapping routes to the same receiver

The payment page matches one on-call route in `retire-audit.yml`. In `overlap.yml`, a new cluster route selects the same receiver and uses `continue: true`, so the page also matches the original route. The default receiver-set check passes. From the exported `routing-replay/` directory, run this check to see the increase. [Overlapping route configuration](../demo/payment-routing-overlap.yml)

```sh
incident-to-promtool compare-routing page.webhook.json warning.webhook.json \
  --before retire-audit.yml --after overlap.yml \
  --fail-on duplicate-match-increase --changed-only
```

The command exits **1**. The page matches `payments-oncall` twice, up from once. The warning still matches `payments-triage` once and passes. The counts come from `amtool config routes test`, which evaluates the routing tree offline. A running Alertmanager handles notification delivery separately.

For each captured alert and receiver, the check fails when the proposed count exceeds the baseline count **and reaches at least two**. A new receiver matched twice (0 → 2) fails, as does an existing overlap that grows (2 → 3). A first match (0 → 1), a stable overlap (2 → 2) and removing a duplicate (2 → 1) all pass. The JSON report records `before_match_counts` and `after_match_counts` for each alert.

## Check several routing conditions in one replay

A PR can remove a webhook and introduce overlapping routes while leaving every receiver name unchanged. From the exported `routing-replay/` directory, repeat `--fail-on` to check both changes against the same alerts. To see the results in a test runner, add the optional JUnit output shown here. [Get the demo files](#try-the-alertmanager-routing-demo)

```sh
incident-to-promtool compare-routing page.webhook.json warning.webhook.json \
  --before with-webhook.yml --after overlap.yml \
  --fail-on integration-removal --fail-on duplicate-match-increase \
  --format json --junit-report pr-routing.xml
```

The command exits **1**. For the page, `payments-oncall` loses its only webhook and its route matches increase from one to two. The warning passes. The JSON summary records `failed_alerts: 1`, and JUnit shows one failed case out of two. Adding the two gate counts would count the same page twice.

With two or more distinct gates the JSON uses `schema_version: 2`. The top-level `fail_on` array lists selected gates in command-line order. Each alert’s `failed_gates` lists the gates it failed in that order, or `[]` when it passes. Repeating a name checks it once. A single distinct gate keeps the version 1 JSON format, and omitting `--fail-on` selects `any-change`. An unknown gate name exits **2**.

## Run the receiver check on pull requests

Add this workflow to the repository that owns your Alertmanager config. Replace `alertmanager.yml`, `incidents` and `payments-oncall` with your config, capture directory and on-call receiver. The check compares the PR's base and head configurations using all base captures plus any new or edited captures from the PR. A capture deleted in the PR still exercises the proposed routes. The example flags any page that loses its on-call receiver or starts matching the same receiver along more routes. [Example receiver diff](../demo/kubernetes/payment-routing-comparison.md)

```yaml
name: Check alert receivers
on: pull_request
permissions:
  contents: read
jobs:
  routing:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@d23441a48e516b6c34aea4fa41551a30e30af803 # v6
        with:
          ref: ${{ github.event.pull_request.head.sha }}
          fetch-depth: 0
          persist-credentials: false
      - uses: cynkai/incident-to-promtool/compare-routing@v0.25.0
        id: routes
        with:
          before: alertmanager.yml
          before-ref: ${{ github.event.pull_request.base.sha }}
          after: alertmanager.yml
          after-ref: ${{ github.event.pull_request.head.sha }}
          webhook-dir: incidents
          webhook-ref: ${{ github.event.pull_request.base.sha }}
          include-webhook-ref: ${{ github.event.pull_request.head.sha }}
          fail-on: |
            protected-removal
            duplicate-match-increase
          protect-receivers: |
            payments-oncall
          junit: 'true'
      - name: Save receiver reports
        if: ${{ !cancelled() && steps.routes.outputs.report-path != '' }}
        uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7.0.2
        with:
          name: receiver-report
          path: |
            ${{ steps.routes.outputs.report-path }}
            ${{ steps.routes.outputs.junit-path }}
```

The example pins the Action to version `v0.25.0`. Use `@v0.25` to follow patch releases in the 0.25 series. The `junit` input adds a JUnit XML file alongside the JSON report. Both files are available when the routing check passes or finds a regression.

The optional `include-webhook-ref` input requires both `webhook-dir` and `webhook-ref`. Remove it to use the base captures alone. To replay selected captures in a specific order, replace both directory inputs (`webhook-dir` and `include-webhook-ref`) with a multiline `webhooks` list. Omit `webhook-ref` and `include-webhook-ref` to read captures from the runner's working directory, for example when a previous step generated them.

On a failed comparison, open GitHub Checks to see up to ten error annotations. Each identifies one failed alert by capture path and alert index and names the gates it failed. An annotation links to the candidate configuration file when its contents in the runner workspace match the bytes used in the comparison. Otherwise the message identifies the candidate without a file link. The job log counts additional failures, and the `receiver-report` artifact contains the full JSON and JUnit results for every alert. To turn off per-alert annotations, set `annotations: 'false'` on the routing step.

To reproduce this workflow locally, fetch the PR commits into your config repository. Set `BASE_SHA` and `HEAD_SHA` to `before.commit` and `after.commit` from the JSON report and run the same gates.

```sh
incident-to-promtool compare-routing --before alertmanager.yml --before-ref "$BASE_SHA" \
  --after alertmanager.yml --after-ref "$HEAD_SHA" \
  --webhook-dir incidents --webhook-ref "$BASE_SHA" --include-webhook-ref "$HEAD_SHA" \
  --fail-on protected-removal --protect-receiver payments-oncall \
  --fail-on duplicate-match-increase --changed-only
```

List one gate per line under `fail-on`, or use a single value. With multiple distinct gates, `steps.routes.outputs.failed-alerts` counts each failed alert once. Include `protect-receivers` whenever you select `protected-removal`, with one receiver per line. To cover every receiver, use `removal` for losses or the default `any-change` for additions and losses. Completed comparisons expose `passed`, `alerts`, `changed`, `removed-from` and `report-path`. In protected mode, `protected-losses` counts the alerts that lost at least one protected receiver. A page that loses two protected receivers counts once. Large job summaries show up to 20 changed alerts. With multiple gates, the preview gives an example of each failed gate first, as space permits. The upload step keeps the full JSON for either verdict. [Action inputs and outputs](../compare-routing/action.yml)

To check notification integrations, include `integration-removal` in `fail-on`. The Action output `integration-reductions` counts alerts with a reduction at a retained receiver. `integration-failures` counts alerts that failed this gate, including those that lost a receiver. Each affected alert counts once in each applicable output. [Replay the example locally](#catch-a-removed-notification-integration)

To keep existing webhook destinations, add `webhook-target-removal` to `fail-on`. The output `webhook-target-failures` counts alerts that lost at least one baseline target occurrence. One page losing two destinations counts once. [Replay a webhook replacement](#catch-a-webhook-redirected-to-a-different-destination)

To keep resolved notifications on the same webhook destinations, add `resolved-webhook-loss`. The output `resolved-webhook-failures` counts affected alerts. [Replay a firing-only webhook](#catch-a-webhook-that-stops-sending-recovery-notifications)

To check for overlapping routes, include `duplicate-match-increase` in `fail-on`. The `duplicate-match-increases` output counts affected alerts, counting an alert once even if multiple receivers gain duplicate matches. The `changed` output still counts receiver-set changes. In the payment example these outputs are `1` and `0`, respectively. [Replay the overlap locally](#catch-overlapping-routes-to-the-same-receiver)

On Linux x86-64 the action downloads a checksum-verified `amtool` 0.35.1 by default. Set `amtool-version: 0.28.1` to use the older supported release. The action uses Python 3.10+ and installs PyYAML 6 in a temporary environment if needed. For offline runs, install PyYAML 6 in the runner's `python3` environment and set the `amtool` input to the installed executable, for example `/usr/local/bin/amtool`.

## Publish routing results as JUnit

Each captured webhook becomes a test suite and each alert becomes a test case. In the payment demo, the change that drops `payments-oncall` produces two cases with one failure. Retiring only `payments-audit` produces two passing cases. Open a failed case to see the receiver sets before and after the change. Suite properties record the input paths, SHA-256 digests and any Git commits used for the replay.

From `named-rules/routing/` in the extracted Kubernetes demo, run the following with the `routing` extra and `amtool` installed. It prints the changed rows in Markdown, writes **all** alert results to a new XML file and exits **1**. The demo artifact also contains the two completed `protected-*.junit.xml` reports. [Open the payment demo](https://github.com/cynkai/incident-to-promtool/actions/workflows/payment-demo.yml)

```sh
incident-to-promtool compare-routing --webhook-dir captures \
  --before audit-continue.yml --after audit-stop.yml \
  --fail-on protected-removal --protect-receiver payments-oncall \
  --changed-only --junit-report routing-results.xml
```

Use `--format junit` to stream XML to standard output. Use `--junit-report FILE` to keep Markdown or JSON output alongside XML from the same replay. Give this option a fresh path for each run. A completed comparison exits **0** or **1** and writes the file. An invalid input or an occupied report path exits **2** and leaves existing files intact.

For GitLab merge request pipelines, this job compares the diff base to the checked-out commit and publishes the cases to the **Tests** tab. Use a runner with the CLI, its `routing` extra and `amtool` installed. Set the config path, capture directory and receiver name to match your repository.

```yaml
alert-routing:
  rules:
    - if: '$CI_PIPELINE_SOURCE == "merge_request_event"'
  variables:
    GIT_DEPTH: "0"
  script:
    - >-
      incident-to-promtool compare-routing --webhook-dir incidents
      --webhook-ref "$CI_MERGE_REQUEST_DIFF_BASE_SHA"
      --before alertmanager.yml --before-ref "$CI_MERGE_REQUEST_DIFF_BASE_SHA"
      --after alertmanager.yml --after-ref "$CI_COMMIT_SHA"
      --fail-on protected-removal --protect-receiver payments-oncall
      --junit-report "routing-${CI_JOB_ID}.xml"
  artifacts:
    when: always
    reports:
      junit: "routing-${CI_JOB_ID}.xml"
```

In a Jenkins Declarative Pipeline, pass `--junit-report "routing-${BUILD_NUMBER}.xml"` to the CLI in your shell step. Add this block to the same stage to publish the current build's results even when a case fails.

```groovy
post {
    always {
        script {
            def report = "routing-${env.BUILD_NUMBER}.xml"
            if (fileExists(report)) {
                junit testResults: report
            }
        }
    }
}
```
