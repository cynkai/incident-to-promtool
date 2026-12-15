# Incident to Promtool

**Turn a past incident into a native `promtool` test.** Replay a trusted Prometheus rule to generate the expected alerts at every evaluation. Check a proposed change against the same samples, or test which Alertmanager receivers would get the page.

[Quickstart](#quickstart) · [Share a replay](#share-a-replay-in-one-zip) · [Mask labels](#mask-labels-before-sharing) · [Record from Prometheus](#record-directly-from-prometheus) · [한국어 사용 가이드](#장애-기록으로-promtool-테스트-만들기) · [Generated test](demo/record/queue.test.yml) · [Comparison report](demo/record/review.md) · [More examples](#more-examples)

[![Four handpicked checkpoints pass. Recording all six evaluations catches a change in the firing pod at minutes two and three.](demo/record/timeline.svg)](#generate-a-regression-test)

## Quickstart

### Generate a regression test

A saved [Prometheus response](demo/record/incident.matrix.json) and a [trusted rule](demo/record/before.rules.yml) are enough to generate a test. [Install the CLI](#install-the-cli-from-github), then run this inside the extracted [example ZIP](https://github.com/cynkai/incident-to-promtool/archive/refs/tags/demo-record-v0.25.0.zip) or in `demo/record/` from a clone.

```sh
incident-to-promtool record --matrix incident.matrix.json --rule-file before.rules.yml \
  --alertname QueueBacklog --output second.test.yml --summary-format json > second.json
```

`record` finds the first and last samples, records the expected alerts at every evaluation and checks the result with `promtool` before saving it. The generated file matches [queue.test.yml](demo/record/queue.test.yml) byte for byte. To try the prebuilt test with just `promtool` 3.9+, run `promtool test rules queue.test.yml`.

```sh
incident-to-promtool compare second.test.yml --capture-summary second.json \
  --before before.rules.yml --after after.rules.yml
```

The two-minute average matches **6/6** evaluations. Switching to the latest queue depth changes the firing pod at **2m** and **3m**. The candidate matches **4/6** and `compare` exits **1**. [See the chart](demo/record/timeline.svg) · [Read the report](demo/record/review.md) · [Why four handpicked checks pass](#count-distinct-alert-instances)

### Install the CLI from GitHub

Use Python 3.10+ and put `promtool` 3.9+ on your `PATH`. [Get promtool](https://github.com/prometheus/prometheus/releases/tag/v3.11.0) from the official Prometheus release.

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install 'incident-to-promtool @ https://github.com/cynkai/incident-to-promtool/archive/refs/tags/v0.25.0.zip'
```

The package includes the same example. To generate the test and reports offline in a new directory, run these commands. You can also run the quickstart inside `recorded/`.

```sh
incident-to-promtool demo --record --output-dir recorded
cd recorded
promtool test rules queue.test.yml
```

On Linux x64 with Python 3.10+, `bash scripts/demo.sh --record --output-dir recorded` from a clone downloads and verifies a pinned `promtool` if needed. In a fork, choose **Run workflow → record** in [Payment replay demo](https://github.com/cynkai/incident-to-promtool/actions/workflows/payment-demo.yml) and download `payment-queue-record`.

### Share a replay in one ZIP

A native test reads its rules from disk. To preserve the exact rules you tested, use `--bundle` in place of `--output` with any `record` input. Run this from the quickstart folder.

```sh
incident-to-promtool record --matrix incident.matrix.json --rule-file before.rules.yml \
  --alertname QueueBacklog --bundle my-incident.zip
incident-to-promtool verify-bundle my-incident.zip --replay
incident-to-promtool compare-bundle my-incident.zip --after after.rules.yml
```

Your teammate can replay the baseline offline with just the ZIP, the CLI and `promtool`. The second command checks every hash in the manifest, then runs the archived test and rules in a temporary directory. The baseline passes **6/6** checks. The last command tests a new rule file against the same samples. It passes **4/6** checks and exits **1**.

To skip recording, run the last two commands with `recording.zip` in place of `my-incident.zip`. Find it in the [example download](https://github.com/cynkai/incident-to-promtool/archive/refs/tags/demo-record-v0.25.0.zip) or the `payment-queue-portable` artifact from **Payment replay demo → portable** in a fork.

The ZIP preserves the full rule files and a single capture of the raw samples. It includes the verified test, offline config with expected alerts, coverage and capture summary. Add `--summary-format json` to print the same summary as `capture.json`.

Check the ZIP for sensitive data before sharing it. Manifest hashes verify internal consistency only. Confirm the source before replaying a bundle.

### Mask labels before sharing

Replace real pod names with aliases such as `masked-0001` and reproduce the same regression. Run inside the extracted [example ZIP](https://github.com/cynkai/incident-to-promtool/archive/refs/tags/demo-record-v0.25.0.zip), or use `my-incident.zip` from the previous step in place of `recording.zip`.

```sh
incident-to-promtool redact-bundle recording.zip --list-labels
incident-to-promtool redact-bundle recording.zip --label pod --output shared.zip
incident-to-promtool compare-bundle shared.zip --after after.rules.yml
```

The baseline still matches **6/6** checkpoints. The comparison catches the same pod changes at **2m** and **3m** and exits **1** with **4/6** matches.

- `--list-labels` counts three distinct `pod` values across three series and four expected alerts without printing the values or running `promtool`. It also counts rule files and annotations and flags any external URL.
- Repeat `--label` for multiple keys. Matching nonempty values get the same alias across input series, expected alerts and external labels. Literal matches in rendered annotations change too. The ZIP stores no mapping. `__name__` and `alertname` are reserved.
- Before saving, the CLI checks all hashes and replays the original and masked tests with `promtool` (or `--promtool PATH`). Both `redact-bundle` commands accept `--format json`. The second reports the new ZIP’s SHA-256.

Redaction exits **0** on success and **2** for invalid input or tool errors. It stops without writing (exit **1**) if the destination exists, a key has no nonempty values, a replay disagrees or a literal remains in rules, metadata, other labels or the external URL. For example, masking `service` here fails because the rule group name also contains its value.

**Review `shared.zip` before sharing.** Aliases are deterministic. Check the unchanged rules, samples, timestamps, remaining labels and URLs. Free text may still include encoded or derived identifiers.

The example includes `masked.zip` and reports. In a fork, choose **Payment replay demo → Run workflow → redact** and download `payment-queue-redact`.

### Record directly from Prometheus

Set the URL, rule file and alert name for your service. Replace the example dates with a window where the server has samples for your metric. Match the production evaluation interval and include enough history for range queries and `for` timers.

```sh
incident-to-promtool record --prometheus-url http://localhost:9090 \
  --start 2025-01-01T00:00:00Z --end 2025-01-01T00:05:00Z --evaluation-interval 1m \
  --rule-file before.rules.yml --alertname QueueBacklog --selector queue --output live.test.yml
```

Repeat `--selector` for each raw metric selector. For automatic discovery, install the `planner` extra and replace `--selector queue` with `--auto-selectors`.

```sh
python3 -m pip install 'incident-to-promtool[planner] @ https://github.com/cynkai/incident-to-promtool/archive/refs/tags/v0.25.0.zip'
```

Automatic discovery sends the selected alerts’ PromQL and their recording-rule dependencies to the server’s `/api/v1/parse_query` endpoint. Supply all relevant rule files. Use explicit selectors for dynamic metric names, queries inside templates or extra metrics needed by a candidate.

### Record your own incident

- Without a config, supply at least one `--rule-file`. Repeat it for additional files. Repeat `--alertname` to select multiple alerts. Each must fire at least once. The [review extra](#catch-a-renamed-alert) enables `--all-alerts` and `--allow-silent`. The latter accepts quiet alerts after checking that the rules exist.
- Repeat `--matrix` for saved raw responses from `/api/v1/query` with a range selector. Without a config, `--matrix -` reads one JSON response from stdin and can be combined with files.
- The default window includes the earliest and latest samples across all inputs. Provide both `--start` and `--end` with time zones for a single timestamp, a custom window or a live capture.
- Match `--evaluation-interval` to production (default `1m`). The default `--sample-interval auto` preserves sample times and leaves gaps unfilled. Recording includes the first tick and the last tick at or before the end, up to 10,000 checkpoints including existing expectations.
- To keep existing expectations, supply external labels or set [group order](#replay-rule-group-order), use `record record.json` with a [capture config](demo/record/record.json). Put the window, intervals and selectors in the file and omit their command-line options. Existing expectations must pass and stay in the test.

In `second.json`, `recording.source` shows how the capture window was chosen. `recording.alerts` gives the number of firing evaluations and the first and last firing offsets per alert. `recording.rule_files` lists the baseline paths and SHA-256 hashes. Review the behavior before accepting it as a requirement. Inspect samples, labels and rendered annotations before sharing.

### More examples

| What are you changing? | Read a sample report | Run the replay |
| --- | --- | --- |
| A Prometheus alert rule | [See which rule meets the seven-minute deadline](demo/payment-rule-review.md) | [Run the payment rule demo](#check-a-firing-deadline) |
| An alert name | [See why two quiet checkpoints pass after a rename](demo/missing_rule/review.md) | [Check alert rule coverage](#catch-a-renamed-alert) |
| A per-pod alert threshold | [See three pods firing between passing checkpoints](demo/fanout/review.md) | [Limit simultaneous alerts](#limit-simultaneous-alerts) |
| A `topk` expression | [See one alert rotate across three pods](demo/churn/review.md) | [Count distinct alert instances](#count-distinct-alert-instances) |
| An alert’s `for` duration | [See a false alarm despite 3/3 passing checkpoints](demo/quiet/review.md) | [Check the quiet period](#catch-a-false-alarm-between-checkpoints) |
| An alert shared by several regions | [See how one region hides a late page in another](demo/region/review.md) | [Check alert timing by region](#check-alert-timing-by-region) |
| An alert built on OpenTelemetry metrics | [See the firing alert point to the wrong cluster](demo/otel/review.md) | [Replay the CPU alert](#replay-an-opentelemetry-cpu-alert) |
| An alert that reads a recording rule | [See why the queue alert fires one minute late](demo/group_order/review.md) | [Replay rule group order](#replay-rule-group-order) |
| An Alertmanager route | [See which change drops the on-call page](demo/payment-routing-review.md) | [Run the routing demo](#try-the-alertmanager-routing-demo) or import a [saved Alertmanager webhook](#verify-the-receiver-on-a-saved-webhook), [live alert snapshot](#capture-alerts-from-a-running-alertmanager) or [Grafana webhook](#replay-a-grafana-webhook) |

### Check a firing deadline

```sh
incident-to-promtool demo --output-dir payment-demo
```

The ten-minute replay checks that `PaymentErrorsHigh` is quiet at **1m30s** and firing at **7m**. It also measures first firing against a **7m** deadline. Times are measured from the start of replay.

| Rule | Checkpoints matched | First firing | Deadline |
| --- | ---: | ---: | --- |
| Baseline (`for: 6m`) | 1/2 | 9m30s | Missed |
| Default candidate (`for: 2m`) | 2/2 | 5m30s | Met |

Deploying this alert with Helm or Kustomize? Check that the rendered `PrometheusRule` still has the rule that fired at 5m30s. [Verify a rendered PrometheusRule](#verify-a-rendered-prometheusrule) · [See the edits that made it miss the deadline](#explain-a-change-to-an-alert)

Would that alert still reach the payment on-call route? Changing `severity` from `page` to `warning` keeps the same firing time and selects a different Alertmanager receiver. You can also replay routing changes before a merge, for example to retire an audit receiver while keeping every payment page on call. [Protect an on-call receiver](#protect-an-on-call-receiver) · [View routing results in CI](#publish-routing-results-as-junit)

Try two hold times one second apart. The rule evaluates every 30 seconds. With `3m30s` it fires exactly at **7m**. With `3m31s` it first fires at **7m30s**, and the command exits **1**.

```sh
incident-to-promtool demo --candidate-for 3m30s --output-dir on-time
incident-to-promtool demo --candidate-for 3m31s --output-dir late
```

Both runs save the fixture, rules, capture summary, and Markdown, JSON, and JUnit reports. Use a new output directory for each run. To use a particular binary, add `--promtool /path/to/promtool`. Compare both candidates on the same capture by running this from the directory containing `on-time/` and `late/`.

```sh
cd on-time
incident-to-promtool compare-candidates payment.test.yml --capture-summary capture.json \
  --before before.rules.yml \
  --candidate on-time after.rules.yml --candidate late ../late/after.rules.yml \
  --timeline-alertname PaymentErrorsHigh --timeline-end 10m --timeline-fire-by 7m
```

The command runs the baseline once, reports both candidates, and exits **1** because `late` misses the deadline. Use your own fixtures and rule files in the same command. [Compare multiple rule sets](#한-장애에서-여러-후보-룰-비교)

To try a hold time in a fork, open **Actions → Payment replay demo → Run workflow** and set `candidate_for`. Select `compare_with_default` to see it beside the default 2m rule in the job summary. The `payment-replay` artifact contains the incident and single-candidate report. The optional `payment-candidates` artifact contains the reference rule and side-by-side results.

To check when an alert clears, run `incident-to-promtool demo --recovery`. Two queue alerts fire on time and pass every checkpoint. One clears at **3m**, while the other stays active past a **4m** deadline. Add `--output-dir queue-replay` to keep the samples, rules, and reports. [Recovery example](#경보-해제-기한)

To test alert flapping, run `incident-to-promtool demo --flapping`. Of the three bundled rules, the **2m** `keep_firing_for` setting avoids a second firing and clears by **9m**. [Flapping example](#경보-재발화-횟수-제한)

### Catch a renamed alert

A teammate renames `QueueBacklog` to `CheckoutQueueBacklog`, but the tests still use the old name. At **2m**, a spike puts the alert into the pending state for one evaluation. Both quiet checkpoints at **0m** and **4m** pass, along with the quiet check for the whole interval. [Read the coverage report](demo/missing_rule/review.md)

Install the `review` extra for PyYAML 6 in your virtual environment.

```sh
python3 -m pip install 'incident-to-promtool[review] @ https://github.com/cynkai/incident-to-promtool/archive/refs/tags/v0.25.0.zip'
incident-to-promtool demo --missing-rule --output-dir missing-demo
cd missing-demo
incident-to-promtool compare queue.test.yml --before before.rules.yml --after after.rules.yml \
  --capture-summary capture.json --timeline-alertname QueueBacklog --timeline-end 4m \
  --timeline-quiet-through 4m --alert-coverage all
```

The demo exits **0** when it reproduces the gap. The comparison exits **1** because `QueueBacklog` has no candidate rule and `CheckoutQueueBacklog` has no checkpoints. Remove `--alert-coverage all` and the same comparison passes.

| `--alert-coverage` | What must be true |
| --- | --- |
| `referenced` | Every alert name in the checkpoints has a candidate alert rule. |
| `all` | The names match in both directions. Every candidate alert name also has a checkpoint. |
| `positive` | In addition to `all`, every name has at least one checkpoint that expects a firing. |

`compare`, `compare-candidates` and `compare-bundle` match exact names across all supplied incidents for each candidate. Recording rules are excluded. One checkpoint covers the name even when several rules or instances share it. Keep checking actual firings and labels with checkpoints and [timing checks](#check-alert-timing-by-region). Coverage is optional and can fail independently even with `--gate regressions`.

To verify a fix, stay in `missing-demo`. Swap the two rule files to restore the original name and add a second trace that expects a page at **7m**. The restored rule matches **5/5** checkpoints across the two incidents. The renamed rule matches **4/5**.

```sh
incident-to-promtool demo --quiet --output-dir sustained > /dev/null
incident-to-promtool compare queue.test.yml sustained/queue.test.yml \
  --capture-summary capture.json --capture-summary sustained/capture.json \
  --before after.rules.yml --after before.rules.yml --alert-coverage positive
```

In a fork, choose **Run workflow → missing-rule** in [Payment replay demo](https://github.com/cynkai/incident-to-promtool/actions/workflows/payment-demo.yml) to run both comparisons. For your own PRs, set `alert-coverage: all` on the GitHub Action. It installs PyYAML automatically and exposes `alert-coverage-passed`.

### Catch a false alarm between checkpoints

Removing `for: 2m` from `QueueBacklog` still passes **3/3 checkpoints**. Both rules are quiet at **0m** and **4m** and firing at **7m**. The candidate also fires at **2m** during a brief spike. [Read the replay report](demo/quiet/review.md)

```sh
incident-to-promtool demo --quiet --output-dir quiet-demo
cd quiet-demo
incident-to-promtool compare queue.test.yml --before before.rules.yml --after after.rules.yml \
  --capture-summary capture.json --timeline-alertname QueueBacklog --timeline-end 8m \
  --timeline-quiet-through 4m --timeline-fire-by 7m
```

The demo exits **0** when it reproduces the false alarm. The comparison exits **1** because of the spike at **2m**. Remove `--timeline-quiet-through 4m` and the same comparison passes. When the sustained backlog starts at **5m**, the candidate fires again. The baseline first fires at **7m**.

The check covers every evaluation from **0s** through **4m** inclusive, even before `--start`. If any matching candidate alert fires, the check fails. Pending alerts and baseline firings do not affect the verdict.

| Where to run the check | How to check for unexpected firings through 4m |
| --- | --- |
| `timeline` | `--quiet-through 4m` |
| `compare`, `compare-candidates`, `compare-bundle` | `--timeline-quiet-through 4m` |
| Timing policy | `"quiet_through": "4m"` |
| GitHub Action | `timeline-quiet-through: '4m'` |

Every test group with a checkpoint for the alert participates, including groups that expect no firings. A missing rule also stays quiet. To check that the rule exists, use [`compare` with `--alert-coverage referenced`](#catch-a-renamed-alert). The standalone `timeline` command checks timing only.

To verify that the rule still fires later, include a positive checkpoint and a firing deadline. Leave at least one evaluation after the quiet period and at or before the deadline. With one-minute evaluations, `--quiet-through 1m --fire-by 90s` leaves no such tick and exits **2**.

**Which hold time works?** On this trace, `for: 1m` and `for: 2m` ignore the spike and fire at **6m** and **7m** respectively. A three-minute hold misses the deadline by one minute. [Compare all four holds](demo/quiet/holds.md)

In a fork, choose **Payment replay demo → Run workflow → quiet**. The `payment-queue-quiet` artifact includes the replay, the four comparisons and a verified one-line patch. The `passing-rules.zip` archive contains the baseline, both passing rules and their evidence. With the [sweep extra](#try-your-own-alert-hold-times) installed, run the same comparison inside `quiet-demo`. The sweep exits **1** because two candidates fail.

```sh
incident-to-promtool compare-candidates queue.test.yml --capture-summary capture.json --before before.rules.yml \
  --vary-alert QueueBacklog --for 0s --for 1m --for 2m --for 3m \
  --timeline-end 8m --timeline-quiet-through 4m --timeline-fire-by 7m \
  --export-passing passing-rules.zip --include-evidence --include-baseline
incident-to-promtool export-candidate passing-rules.zip --candidate 1m --explain
```

To try the one-minute hold on a copy of the baseline, run the following in the same directory. The last command checks that the patched file matches the exact rule that passed.

```sh
incident-to-promtool export-candidate passing-rules.zip --candidate 1m --diff > checkout-1m.patch
git init -q trial
cp before.rules.yml trial/rules-1.yml
git -C trial apply ../checkout-1m.patch
incident-to-promtool export-candidate passing-rules.zip --candidate 1m \
  --check-current --against trial/rules-1.yml --expect candidate
```

### Limit simultaneous alerts

Lowering the `QueueBacklog` threshold from 100 to 10 passes **4/4 checkpoints**. Both rules fire at **1m**, clear at **5m** and never refire. At **3m** the candidate fires on **three pods** while the baseline fires on one. [Read the report](demo/fanout/review.md)

![Four checkpoints pass even as the peak rises from one firing pod to three between checks.](demo/fanout/timeline.svg)

| Firing pods | 0m | 1m | 2m | 3m | 4m | 5m |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `queue > 100` | 0 | 1 | 1 | 1 | 1 | 0 |
| `queue > 10` | 0 | 1 | **2** | **3** | 1 | 0 |

```sh
incident-to-promtool demo --fanout --output-dir fanout-demo
cd fanout-demo
incident-to-promtool compare queue.test.yml --before before.rules.yml --after after.rules.yml \
  --capture-summary capture.json --timeline-alertname QueueBacklog --timeline-end 5m \
  --timeline-fire-by 1m --timeline-resolve-by 5m --timeline-max-refires 0 \
  --timeline-max-firing-instances 1
```

The demo exits **0** when it reproduces the spike. The comparison exits **1** because two instances fire at **2m**, exceeding the limit of one. Adding `--timeline-match-label pod=worker-1` would count only the original pod and miss the spike.

**Try a threshold of 50 on this trace.** Only `worker-1` exceeds 50, so the comparison passes the limit and all four checkpoints. Choose thresholds for your own queues using their incident data.

```sh
sed 's/queue > 10$/queue > 50/' after.rules.yml > fixed.rules.yml
incident-to-promtool compare queue.test.yml --before after.rules.yml --after fixed.rules.yml \
  --capture-summary capture.json --timeline-alertname QueueBacklog --timeline-end 5m \
  --timeline-fire-by 1m --timeline-resolve-by 5m --timeline-max-refires 0 \
  --timeline-max-firing-instances 1
```

In a fork, choose **Run workflow → fanout** in [Payment replay demo](https://github.com/cynkai/incident-to-promtool/actions/workflows/payment-demo.yml) to download both `review.md` and `fixed.md`.

In `review.json`, `timeline.instance_gate.groups` shows each peak, the first time the candidate exceeded the limit and how many evaluations exceeded it. [Compare the two instance limits](#count-distinct-alert-instances)

### Count distinct alert instances

What if only one pod fires at a time, but the pod keeps changing? Both rules pass **4/4 checkpoints** and peak at one firing instance. The candidate reaches **three distinct instances** during the incident. [Read the report](demo/churn/review.md)

The baseline uses `topk` to select the pod with the highest two-minute average queue depth in each service. It picks `worker-1` from **1m** through **4m**. Switching to the latest queue depth selects `worker-1 → worker-2 → worker-3 → worker-1`.

![The distinct count rises to two at minute two and three at minute three. Returning to worker-1 leaves it at three.](demo/churn/timeline.svg)

```sh
incident-to-promtool demo --churn --output-dir churn-demo
cd churn-demo
incident-to-promtool compare queue.test.yml --before before.rules.yml --after after.rules.yml \
  --capture-summary capture.json --timeline-alertname QueueBacklog --timeline-end 5m \
  --timeline-fire-by 1m --timeline-resolve-by 5m --timeline-max-refires 0 \
  --timeline-max-firing-instances 1 --timeline-max-distinct-instances 1
```

The demo exits **0** when it reproduces the change. The comparison exits **1** because `worker-2` becomes the second distinct instance at **2m**. In `review.json`, `timeline.distinct_instance_gate.groups` shows the counts for both rules and names `pod` in `after_varying_labels`. This list includes label keys whose value or presence varies among the firing instances.

To restore the averaging rule, rerun the comparison with `--before after.rules.yml --after before.rules.yml`. Both limits now pass. In a fork, choose **Run workflow → churn** in [Payment replay demo](https://github.com/cynkai/incident-to-promtool/actions/workflows/payment-demo.yml) to download `review.md` and `restored.md`.

| Where to set the limit | At most one at a time | At most one across the replay |
| --- | --- | --- |
| `timeline` | `--max-firing-instances 1` | `--max-distinct-instances 1` |
| `compare`, `compare-candidates`, `compare-bundle` | `--timeline-max-firing-instances 1` | `--timeline-max-distinct-instances 1` |
| Timing policy | `"max_firing_instances": 1` | `"max_distinct_instances": 1` |
| GitHub Action | `timeline-max-firing-instances: '1'` | `timeline-max-distinct-instances: '1'` |

Each [matching final label set](#check-alert-timing-by-region) identifies one firing instance. Returning after a gap or changing annotations leaves its identity unchanged. Alertmanager may group several instances into one notification.

Both limits apply to the candidate in each test group with a checkpoint for the alert, including quiet groups. They cover **0s through the end** even if `--start` hides earlier ticks. Use nonnegative integers. A limit of `0` requires silence and conflicts with firing, recovery, delay and refire checks.

### Check alert timing by region

Raising the queue threshold from 10 to 50 passes both checkpoints at **0m** and **3m**. A deadline on `QueueBacklog` alone also passes because west fires at **1m** under both rules. East moves from **1m** to **3m**. The demo exits **0** when it reproduces that missed deadline. [Regional timing report](demo/region/review.md)

```sh
incident-to-promtool demo --region --output-dir region-demo
cd region-demo
incident-to-promtool timeline queue.test.yml --before before.rules.yml --after after.rules.yml \
  --alertname QueueBacklog --match-label region=east --end 5m --fire-by 1m
```

The `timeline` command exits **1**. Omit `--match-label region=east` to see the combined timeline. To enforce both deadlines in CI, run this from the same directory. The policy checks west and east separately and exits **1** for east. [Timing policy](demo/region/timing.policy.json)

```sh
incident-to-promtool compare queue.test.yml --before before.rules.yml --after after.rules.yml \
  --timeline-policy timing.policy.json
```

For one check, use `--match-label KEY=VALUE` with `timeline`, `--timeline-match-label KEY=VALUE` with comparison commands, or `timeline-match-labels` in the GitHub Action (one pair per line). Repeat the option to require every pair on the same firing alert. Matching uses the final alert labels and permits extra labels. Use each UTF-8 key once and supply an exact, nonempty value. The keys `alertname` and `__name__` are reserved.

Each policy check can specify `"match_labels": {"region": "east"}`. A tick counts as firing if **any** matching instance fires. To give each service in east its own deadline, add a separate check per service with both `region` and `service`. Firing deadlines, recovery deadlines and refire limits require a checkpoint that expects a matching alert in the test group. A delay limit uses groups with a matching baseline firing. Checkpoint comparisons still cover all alert instances.

Label checks read the alert instances reported by `promtool test rules` in JUnit, including labels set by the rule. If the labels cannot be decoded, the command stops with exit **2**. CI exercises this format on promtool 3.9.0 and 3.11.0.

### Replay an OpenTelemetry CPU alert

With the CLI and `promtool` installed, run this offline replay of `system.cpu.utilization`. Both rules fire at **1m** for the `checkout` namespace. The baseline points responders to staging. The candidate reads the production cluster and URL from the Prometheus deployment, so the notification matches the incident.

```sh
incident-to-promtool demo --otel --output-dir otel-demo
```

The directory contains the captured samples, both rules, the generated test and the Markdown, JSON and JUnit reports. [See the annotation change](demo/otel/review.md) · [Inspect the incident configuration](demo/otel/demo.json)

### Replay rule group order

The checkout queue depth jumps to 120 at **1m**. A recording rule sums the depth, and an alert fires when its result exceeds 100. Run the bundled incident with `promtool` on your `PATH`.

```sh
incident-to-promtool demo --group-order --output-dir order-demo
```

The incident JSON sets `"group_eval_order": ["paging", "recording"]`. At each evaluation tick, `promtool` runs the alert group first, so the alert sees the previous recording and fires at **2m**. The candidate places the recording rule above the alert in the same group. It fires at **1m** and passes all three checkpoints. [Rule change](demo/group_order/after.rules.yml) · [Full replay report](demo/group_order/review.md)

Set `group_eval_order` at the top level of your incident JSON to exercise a particular order in `promtool`. Use the exact rule group names, once each. Only the relative order of listed groups is specified. A listed name absent from the rule files has no effect. The setting controls the test at shared evaluation ticks. Production rule groups are scheduled separately. For a dependency that needs the same tick's value, put the producer before its consumer in one group. [Prometheus rule test configuration](https://github.com/prometheus/prometheus/blob/v3.11.0/docs/configuration/unit_testing_rules.md#L28-L35) · [Recording rule evaluation](https://github.com/prometheus/prometheus/blob/v3.11.0/docs/configuration/recording_rules.md#L43-L50)

To find cross-group references in your own rules, run `plan-capture` with the `planner` extra and a running Prometheus. From a clone, this command lists `checkout:queue_depth:sum` in the JSON field `group_dependencies`, with its producer group `recording` and consumer group `paging`. [Plan a capture from rule files](#캡처할-시계열-계획)

```sh
incident-to-promtool plan-capture demo/group_order/before.rules.yml --alertname CheckoutQueueBacklog \
  --prometheus-url http://localhost:9090 --show-group-dependencies
```

### Try the Alertmanager routing demo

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

### Try your own alert hold times

Test both settings on the same baseline rule. The `sweep` extra supplies the YAML parser.

```sh
python3 -m pip install 'incident-to-promtool[sweep] @ https://github.com/cynkai/incident-to-promtool/archive/refs/tags/v0.25.0.zip'
incident-to-promtool demo --sweep --for 0s --for 1m --for 2m \
  --keep-firing-for 0s --keep-firing-for 1m --keep-firing-for 2m \
  --output-dir queue-review --save-passing --include-evidence
incident-to-promtool export-candidate queue-review/passing-rules.zip --explain
```

| Firing delay (`for`) | Retain for 0s | Retain for 1m | Retain for 2m |
| --- | --- | --- | --- |
| 0s | Fires on spike | Fires on spike | Fires on spike |
| 1m | Refires at 5m | **Pass** | Clears at 5m, due by 4m |
| 2m | Misses 2m firing deadline | Misses 2m firing deadline | Misses 2m firing deadline |

The table shows one reason each failing pair was rejected. Open `queue-review/review.md` for the first blocking checkpoint and timing check per pair, followed by the full firing and clearing observations. [Read the passing rule’s report](demo/recovery/example-review.md) · [See all nine candidates on GitHub](https://github.com/cynkai/incident-to-promtool/actions/runs/46289942140)

Send `queue-review/passing-rules.zip` to a reviewer. With just the CLI, they can use `--explain` to read the recorded checkpoints, first firing, refires and recovery times. For this candidate the two sustained backlogs both triggered at **2m** and cleared at **8m** and **4m**. The brief spike passed all three quiet checkpoints.

To save the tested YAML and its original Markdown and JSON reports together, run the following command. If several candidates passed, use `--list` to see their names and add `--candidate 'NAME'` to select one.

```sh
incident-to-promtool export-candidate queue-review/passing-rules.zip --output-dir selected-rules --include-evidence
```

To run it in a fork, open **Payment replay demo → Run workflow**, select `sweep`, enter `0s 1m 2m` in both duration lists and enable `save_passing`. The job extracts the sole passing rule, replays it against the three fixtures and compares both reports byte for byte with the archived evidence. Download `payment-queue-sweep` for the ZIP, the independent replay and the samples. [Open the replay workflow](https://github.com/cynkai/incident-to-promtool/actions/workflows/payment-demo.yml)

For your own fixtures, use `compare-candidates --vary-alert NAME` with either option or both. Supplying one option leaves the other setting at its baseline value. To try just the retention values on two incidents, omit `--for` from the demo. [Replay your own rule](#경보-발화와-유지-시간을-함께-비교) · [View a completed retention comparison](https://github.com/cynkai/incident-to-promtool/actions/runs/46283043697)

### Test passing rules on a new incident

Two of nine alert settings pass both sustained backlog incidents. Would either raise a false alarm during a brief spike? The holdout demo sets that third trace aside until the first comparison has finished. Run it locally with the CLI's `sweep` extra installed.

```sh
incident-to-promtool demo --holdout --output-dir queue-holdout
```

| Candidate saved after the first two incidents | State at 1m | State at 2m | State at 3m |
| --- | --- | --- | --- |
| `for=0s, keep_firing_for=1m` | Firing | Firing | Quiet |
| `for=1m, keep_firing_for=1m` | Quiet | Quiet | Quiet |

Open `training.md` and `holdout.md` inside `queue-holdout/` to see both decisions. To replay the second comparison yourself, run this inside that directory. It exits **1** because one of the two candidates fires on the spike. [Compare the two finalists](demo/recovery/holdout-review.md)

```sh
incident-to-promtool compare-candidates spike.test.yml --capture-summary spike.capture.json \
  --before baseline.rules.yml --from-passing training-passing.zip
```

Use the same command with your own fixtures and current baseline. It reads the tested rule bytes directly from the ZIP and evaluates the baseline once. To narrow the comparison, repeat `--select-candidate 'NAME'` for the names you want. [Archive replay options](#통과한-후보를-새-장애에서-재검사)

To review the winner before adopting the rule, open `winner-review.md`. It shows the same rule passing **6/6 backlog checkpoints** with firing and recovery limits, then **3/3 quiet checkpoints** on the spike. A reviewer with just the two evidence ZIPs and the CLI can reproduce it offline.

```sh
incident-to-promtool export-candidate holdout-passing.zip --explain --also-passed training-passing.zip
```

Add `--format json` for the full comparison from each run. The CLI verifies the selected candidate's rule files in order and checks both archived reports against their SHA-256 digests. It also flags fixture bytes reused across stages and reports when a fixture digest was unavailable. To inspect the tested YAML, run `incident-to-promtool export-candidate holdout-passing.zip --output-dir selected-rules`. [See the generated review](demo/recovery/winner-review.md)

To run it in a fork, select `holdout` in **Payment replay demo → Run workflow**. Download `payment-queue-holdout` for both comparisons, the incident inputs and the winning rule. [Open the replay workflow](https://github.com/cynkai/incident-to-promtool/actions/workflows/payment-demo.yml)

### See exactly which rule lines change

In the payment queue example, the winner keeps the baseline's `for: 1m` and adds `keep_firing_for: 1m`. The saved patch also shows indentation changes from the generated YAML. From inside `queue-holdout/`, reproduce it with the final ZIP and the CLI alone. [View the patch](demo/recovery/winner.patch)

```sh
incident-to-promtool export-candidate holdout-passing.zip --diff
```

For your own comparisons, add `--include-baseline` to `compare-candidates --export-passing FILE.zip` to save the exact native rule files that `promtool` used for the baseline. To compare the candidate with a local rule instead, run `incident-to-promtool export-candidate FILE.zip --diff --against current.rules.yml`. This also works with older archives. Repeat `--against` in replay order for multiple native files. An empty patch means the compared files match byte for byte.

### Check the rules before and after a change

Before applying a reviewed patch, check that the local rule files still match the baseline used in the replay. After the change, use `--expect candidate` on the updated files. To try both checks on the payment queue example, run these commands inside `queue-holdout/`.

```sh
incident-to-promtool export-candidate holdout-passing.zip --check-current --against baseline.rules.yml --expect baseline
incident-to-promtool export-candidate holdout-passing.zip --output-dir winning-rules
incident-to-promtool export-candidate holdout-passing.zip --check-current --against winning-rules/rules-1.yml --expect candidate
```

The check reads the local files and verifies the rule payloads in the ZIP. For native Prometheus files it compares exact bytes, including comments and line endings. With multiple files, repeat `--against` in replay order. The report identifies each file by its position, path and digest. [Check rendered Kubernetes manifests](#verify-a-rendered-prometheusrule)

| Reported state | What the supplied files match |
| --- | --- |
| `baseline` | The complete tested baseline |
| `candidate` | The complete passing candidate |
| `unchanged` | Both complete versions, which have identical rule bytes |
| `partial` | A mixture of baseline and candidate files |
| `drifted` | At least one position matches neither recorded version |

By default either complete version passes. The CLI exits **0** for the expected state, **1** for a mismatch with a report, and **2** for an input error such as an unreadable file or an archive without a baseline. Use `--format json` for full SHA-256 digests. [See the report after a one-line edit](demo/recovery/current-rules-drift.md)

In a GitHub Actions job with Bash and Python 3.10+, check out the rules and make the reviewed ZIP available, then add this step. It fails the job if the supplied file differs from the tested candidate and shows which file differed in the job summary.

```yaml
- name: Verify reviewed payment rule
  uses: cynkai/incident-to-promtool/check-current@v0.25.0
  with:
    archive: review/holdout-passing.zip
    rules: rules/payment-queue.yml
    expect: candidate
```

For multiple files use a YAML block scalar for `rules`, one path per line. If the archive contains multiple passing candidates, supply `candidate` with the exact name. The step publishes `status`, `passed` and `report-path` on both matches and mismatches. [Action inputs and outputs](check-current/action.yml)

### Find the alert missing from a deployment

The payment example deploys a recording rule, the `PaymentErrorsHigh` alert, and a second recording rule. Removing the middle resource shifts the last file into its place. Add `--compare-rule-names candidate` to see that the alert went from one occurrence to zero while both recording rules are still present. [Example report](demo/kubernetes/missing-alert-name.md)

From the `named-rules/` directory of the Kubernetes demo artifact, run the following command. The name comparison uses PyYAML 6. For native rule files you can install the `review` extra with `python3 -m pip install '.[review]'` from a clone. The `kubernetes` extra also supplies the parser.

```sh
incident-to-promtool export-candidate passing-rules.zip --check-current \
  --rule-format kubernetes --against without-payment.yml \
  --expect candidate --compare-rule-names candidate
```

In `check-current` on GitHub Actions, set `compare-rule-names: candidate` to include the same table in the job summary. Choose `baseline` to compare names with the pre-change rules. Names are counted across all supplied files and groups, separately for alerting and recording rules. A count of two falling to one is visible even when the name still exists. The exit code continues to follow the exact file check with `--expect`, so changing only a rule expression can produce `drifted` with matching names.

### Explain a change to an alert

In the payment demo, `PaymentErrorsHigh` is still present, but the rendered rule raises the threshold from more than one to more than two HTTP 500 responses per second and extends `for` from `2m` to `4m`. On the same ten-minute incident, the reviewed rule first fires at **5m30s**. The edited rule stays quiet throughout the replay and misses the **7m** deadline. [Changed rule fields](demo/kubernetes/changed-rule-fields.md) · [Replay timeline](demo/kubernetes/field-change-replay.md)

Run this from `named-rules/` in the Kubernetes demo artifact to see the reviewed and current values side by side.

```sh
incident-to-promtool export-candidate passing-rules.zip --check-current \
  --rule-format kubernetes --against changed-fields.yml \
  --expect candidate --compare-rule-fields candidate
```

Use `compare-rule-fields: candidate` in the GitHub Action, or choose `baseline` to inspect changes since the original replay. This option also works with native files and the `review` extra. It compares expressions and configured labels for alerting and recording rules, plus `for`, `keep_firing_for` and annotations for alerts. Each rule is matched across files by its group, kind and name. If that identity is missing or repeated on either side, the report lists both counts. Use `--format json` for the full values in `rule_fields.changes` and the identities in `rule_fields.unpaired`. The file hashes and `--expect` still determine the exit code.

### Check the labels and annotations of a firing alert

In `changed-metadata.yml`, the payment alert still fires at **5m30s** and meets its **7m** deadline. At 7m the incident test expects `severity="page"` and a summary. The edited rule emits `severity="warning"` and a runbook URL. The timing check passes, but only one of the two alert checkpoints passes. [See the three changed keys](demo/kubernetes/changed-rule-metadata.md)

```sh
incident-to-promtool export-candidate passing-rules.zip --check-current \
  --rule-format kubernetes --against changed-metadata.yml \
  --expect candidate --compare-rule-fields candidate
```

Run this in the same `named-rules/` directory. Each label or annotation change includes its exact `key`, `reference_value` and `current_value` in JSON. A missing key appears as `null`, and a configured empty value appears as `""`. In a Kubernetes manifest these settings live under `spec.groups`. A rule inherits group labels and overrides them by key. Templates appear as configured. The demo's `metadata-replay.md` shows the labels and annotations observed during replay.

### Replay a rule that uses Prometheus external labels or URL

If a rule uses `$externalLabels` or `$externalURL` in a label or annotation template, add the fields it uses at the top level of your incident JSON. Copy the values from the Prometheus instance that evaluated the rule. For `external_url`, use its public base URL (`--web.external-url`). An Alertmanager webhook's `externalURL` identifies the Alertmanager instance that sent the notification. [Prometheus rule test fields](https://github.com/prometheus/prometheus/blob/v3.11.0/docs/configuration/unit_testing_rules.md#L72-L79)

```json
{
  "external_labels": {"cluster": "prod-eu"},
  "external_url": "https://prom.example.invalid/monitoring"
}
```

For example, consider these fields in a payment alert rule.

```yaml
labels:
  source_cluster: '{{ $externalLabels.cluster }}'
annotations:
  source: '{{ $externalURL }}/alerts'
```

At a firing checkpoint, expect `source_cluster` to be `prod-eu` and `source` to be `https://prom.example.invalid/monitoring/alerts`. The external fields supply template values to `promtool`. Input series keep their captured labels, and the expected alerts describe the labels and annotations the rule actually emits. If Alertmanager's delivered alert also has a delivery-only `cluster` label, use `"drop_labels": ["cluster"]` on the webhook expectation and keep the rule's `source_cluster` label. [Webhook-derived expectations](#alertmanager-웹훅으로-기대-동작-만들기)

### Capture a metric with a UTF-8 name

Use the metric and label names your Prometheus stores. For example, the OpenTelemetry payment capture uses the selector `{__name__="system.cpu.utilization","k8s.namespace.name"="checkout","cpu.mode"="user"}`. The planner can derive the selector from a rule, and the generated fixture keeps the original names. [Plan a capture from rules](#캡처할-시계열-계획) · [Sample incident config](demo/otel/demo.json)

Check coverage by passing the metric name itself. From the repository root, this example checks the bundled samples offline.

```sh
incident-to-promtool inspect demo/otel/demo.json --matrix demo/otel/incident.matrix.json \
  --require-metric system.cpu.utilization --format json
```

For a metric name with spaces or a leading digit, pass a JSON string as a single shell argument, for example `--require-metric '"9 requests"'`. Both forms match the exact `__name__` value.

### Replay NaN and infinite samples

Prometheus can return `"NaN"` for a ratio such as `0 / 0`. Captures require finite sample values by default. To preserve these observations, add `"allow_nonfinite_samples": true` at the top level of the incident JSON. This also accepts the exact strings `"+Inf"` and `"-Inf"`. The fixture and bundle retain those values for offline replay.

```sh
incident-to-promtool inspect incident.json --matrix incident.matrix.json \
  --require-metric ratio --max-gap 1m --format json
```

When the capture includes these values, `nonfinite_samples` in the JSON summary counts each kind, for example `{"NaN": 1, "+Inf": 2, "-Inf": 0}`. The `inspect` report also shows the counts for affected series. Overlapping inputs count once per series and timestamp. These samples count as present for metric coverage and gap checks. A missing sample leaves a gap. Prometheus range queries omit internal staleness markers, so their timing cannot be recovered from this input.

### Check which Alertmanager receiver matches

Run this from a clone with `amtool` (from the Alertmanager release you use) on your `PATH`. The example replays the labels of a saved payment webhook against a local routing configuration. [Sample webhook](demo/alertmanager.webhook.json) · [Routing configuration](demo/payment-routing.yml)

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

### Capture alerts from a running Alertmanager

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

### Replay a Grafana webhook

Save the JSON body sent by a Grafana Alerting Webhook contact point. Use `--input-format grafana-webhook` for the default payload with string `"version": "1"`, integer `"truncatedAlerts": 0` and a nonempty `alerts` array. If the contact point uses a custom payload template, check that it still emits these fields and each alert's string-valued `labels`. The output is an Alertmanager v4 fixture containing only the selected labels. [Grafana's default webhook payload](https://github.com/grafana/grafana/blob/c741e02ed61391d52e60b9f931581c029662b591/docs/sources/alerting/configure-notifications/manage-contact-points/integrations/webhook-notifier.md#default-json-payload)

From the exported `routing-replay/` directory, prepare the sample notification and test the proposed route with the resulting fixture. For your own incident, substitute your saved webhook and the baseline and proposed Alertmanager configs. [Sample notification](demo/payment-grafana.webhook.json) · [Get the routing demo files](#try-the-alertmanager-routing-demo)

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

### Prepare a webhook for routing tests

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

### Verify the receiver on a saved webhook

An Alertmanager v4 notification records the receiver for that delivery. With `continue: true`, the same alert can also match other receivers. Before committing a fixture, use `--verify-webhook-receiver` with the configuration that ran during the incident. Every alert in the original webhook must match the recorded receiver under that configuration. The command also checks that the selected labels preserve each alert's receiver set. For an API snapshot with a receiver list per alert, use `--verify-api-receivers`. [Alertmanager webhook format](https://prometheus.io/docs/alerting/latest/configuration/#webhook_config)

From the exported `routing-replay/` directory, verify the on-call notification against `baseline.yml`. Supply the proposed configuration with `--verify-config` to ensure the selected labels reproduce its routing decisions too. [Sample on-call notification](demo/payment-oncall-delivery.webhook.json) · [Get the routing demo files](#try-the-alertmanager-routing-demo)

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

### Compare Alertmanager routes before merging

Adding an audit receiver above the payment on-call route can drop the on-call page. Alertmanager stops at the first matching sibling unless the route sets `continue: true`. Replay the same saved webhook through both configurations to see which receivers each alert gained or lost. From a clone with the `routing` extra and `amtool` installed, try the change that keeps the on-call receiver. [Original route](demo/payment-routing.yml) · [Route with audit copy](demo/payment-routing-audit.yml)

```sh
incident-to-promtool compare-routing demo/alertmanager.webhook.json \
  --before demo/payment-routing.yml --after demo/payment-routing-audit.yml --fail-on removal
```

The payment demo compares two alerts. The original configuration routes the page to `payments-oncall` and the warning to `payments-triage`. [Read the receiver diff for both alerts](demo/kubernetes/payment-routing-comparison.md)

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

### Protect an on-call receiver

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

### Catch a removed notification integration

Suppose a PR keeps the `payments-oncall` route but deletes its only notification webhook. The receiver still matches the payment page. From inside the demo’s exported `routing-replay/` directory, replay the captured page and warning against both configurations. The check runs locally without sending a notification. [Get the demo files](#try-the-alertmanager-routing-demo) · [Baseline receiver configuration](demo/payment-routing-webhook.yml) · [Proposed configuration](demo/payment-routing.yml)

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

### Catch a webhook redirected to a different destination

A PR redirects the payment webhook to staging. The page still selects `payments-oncall`, and the receiver still has one webhook. From the exported `routing-replay/` directory, run both checks on the same alerts. [Get the demo files](#try-the-alertmanager-routing-demo)

```sh
incident-to-promtool compare-routing page.webhook.json warning.webhook.json \
  --before with-webhook.yml --after replaced-webhook.yml \
  --fail-on integration-removal --fail-on webhook-target-removal --changed-only
```

The integration count check passes. The command exits **1** because the target check found that the page lost its original destination. The warning still passes. Open `webhook-replaced.json` or `webhook-replaced.junit.xml` for the result. The evidence gives the receiver name, the two totals (one before and one after) and the number of missing baseline entries (one). The reports omit the values of the webhook’s `url` and `url_file` fields.

For each receiver an alert previously matched, the check compares the configured `url` or `url_file` values in its `webhook_configs`. Reordering entries or adding a destination passes. Replacing an entry, removing one copy of a repeated target, or routing the alert away from a receiver with webhooks fails. Each value is compared as written after YAML decoding. A file reference and a literal URL are distinct. Changing the contents of a referenced file or HTTP authentication alone is outside this check. Replay runs offline.

### Catch a webhook that stops sending recovery notifications

The payment webhook can still page the on-call team when an incident starts, yet leave the team waiting for a recovery message after it ends. In the demo, the only edit is `send_resolved: false` on the existing webhook. From the exported `routing-replay/` directory, run both checks. [Get the demo files](#try-the-alertmanager-routing-demo)

```sh
incident-to-promtool compare-routing page.webhook.json warning.webhook.json \
  --before with-webhook.yml --after firing-only.yml \
  --fail-on webhook-target-removal --fail-on resolved-webhook-loss --changed-only
```

The destination check passes. The recovery check fails for the payment page because the number of webhook entries configured to send resolved notifications to its original destination fell from one to zero. The warning still passes. The command exits **1** and the demo exports `resolved-webhook-lost.json` and `resolved-webhook-lost.junit.xml`.

For each captured alert, the check follows its baseline receivers and compares destinations configured to send resolved notifications. It counts repeated entries separately. Turning recovery on for another destination still leaves a loss at the original one. In Alertmanager 0.28.1 and 0.35.1, omitting the webhook’s `send_resolved` field enables recovery notifications. Setting it to `false` or explicitly to `null` disables them. When a mapping uses an anchor with `<<`, the routing checks apply it in source order, as Alertmanager does. A firing capture is enough to check the configuration. Replay runs offline and reports receiver names and counts.

### Catch overlapping routes to the same receiver

The payment page matches one on-call route in `retire-audit.yml`. In `overlap.yml`, a new cluster route selects the same receiver and uses `continue: true`, so the page also matches the original route. The default receiver-set check passes. From the exported `routing-replay/` directory, run this check to see the increase. [Overlapping route configuration](demo/payment-routing-overlap.yml)

```sh
incident-to-promtool compare-routing page.webhook.json warning.webhook.json \
  --before retire-audit.yml --after overlap.yml \
  --fail-on duplicate-match-increase --changed-only
```

The command exits **1**. The page matches `payments-oncall` twice, up from once. The warning still matches `payments-triage` once and passes. The counts come from `amtool config routes test`, which evaluates the routing tree offline. A running Alertmanager handles notification delivery separately.

For each captured alert and receiver, the check fails when the proposed count exceeds the baseline count **and reaches at least two**. A new receiver matched twice (0 → 2) fails, as does an existing overlap that grows (2 → 3). A first match (0 → 1), a stable overlap (2 → 2) and removing a duplicate (2 → 1) all pass. The JSON report records `before_match_counts` and `after_match_counts` for each alert.

### Check several routing conditions in one replay

A PR can remove a webhook and introduce overlapping routes while leaving every receiver name unchanged. From the exported `routing-replay/` directory, repeat `--fail-on` to check both changes against the same alerts. To see the results in a test runner, add the optional JUnit output shown here. [Get the demo files](#try-the-alertmanager-routing-demo)

```sh
incident-to-promtool compare-routing page.webhook.json warning.webhook.json \
  --before with-webhook.yml --after overlap.yml \
  --fail-on integration-removal --fail-on duplicate-match-increase \
  --format json --junit-report pr-routing.xml
```

The command exits **1**. For the page, `payments-oncall` loses its only webhook and its route matches increase from one to two. The warning passes. The JSON summary records `failed_alerts: 1`, and JUnit shows one failed case out of two. Adding the two gate counts would count the same page twice.

With two or more distinct gates the JSON uses `schema_version: 2`. The top-level `fail_on` array lists selected gates in command-line order. Each alert’s `failed_gates` lists the gates it failed in that order, or `[]` when it passes. Repeating a name checks it once. A single distinct gate keeps the version 1 JSON format, and omitting `--fail-on` selects `any-change`. An unknown gate name exits **2**.

### Run the receiver check on pull requests

Add this workflow to the repository that owns your Alertmanager config. Replace `alertmanager.yml`, `incidents` and `payments-oncall` with your config, capture directory and on-call receiver. The check compares the PR's base and head configurations using all base captures plus any new or edited captures from the PR. A capture deleted in the PR still exercises the proposed routes. The example flags any page that loses its on-call receiver or starts matching the same receiver along more routes. [Example receiver diff](demo/kubernetes/payment-routing-comparison.md)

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

List one gate per line under `fail-on`, or use a single value. With multiple distinct gates, `steps.routes.outputs.failed-alerts` counts each failed alert once. Include `protect-receivers` whenever you select `protected-removal`, with one receiver per line. To cover every receiver, use `removal` for losses or the default `any-change` for additions and losses. Completed comparisons expose `passed`, `alerts`, `changed`, `removed-from` and `report-path`. In protected mode, `protected-losses` counts the alerts that lost at least one protected receiver. A page that loses two protected receivers counts once. Large job summaries show up to 20 changed alerts. With multiple gates, the preview gives an example of each failed gate first, as space permits. The upload step keeps the full JSON for either verdict. [Action inputs and outputs](compare-routing/action.yml)

To check notification integrations, include `integration-removal` in `fail-on`. The Action output `integration-reductions` counts alerts with a reduction at a retained receiver. `integration-failures` counts alerts that failed this gate, including those that lost a receiver. Each affected alert counts once in each applicable output. [Replay the example locally](#catch-a-removed-notification-integration)

To keep existing webhook destinations, add `webhook-target-removal` to `fail-on`. The output `webhook-target-failures` counts alerts that lost at least one baseline target occurrence. One page losing two destinations counts once. [Replay a webhook replacement](#catch-a-webhook-redirected-to-a-different-destination)

To keep resolved notifications on the same webhook destinations, add `resolved-webhook-loss`. The output `resolved-webhook-failures` counts affected alerts. [Replay a firing-only webhook](#catch-a-webhook-that-stops-sending-recovery-notifications)

To check for overlapping routes, include `duplicate-match-increase` in `fail-on`. The `duplicate-match-increases` output counts affected alerts, counting an alert once even if multiple receivers gain duplicate matches. The `changed` output still counts receiver-set changes. In the payment example these outputs are `1` and `0`, respectively. [Replay the overlap locally](#catch-overlapping-routes-to-the-same-receiver)

On Linux x86-64 the action downloads a checksum-verified `amtool` 0.35.1 by default. Set `amtool-version: 0.28.1` to use the older supported release. The action uses Python 3.10+ and installs PyYAML 6 in a temporary environment if needed. For offline runs, install PyYAML 6 in the runner's `python3` environment and set the `amtool` input to the installed executable, for example `/usr/local/bin/amtool`.

### Publish routing results as JUnit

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

### Verify a rendered PrometheusRule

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

A Kubernetes `v1/List` or `PrometheusRuleList` with `items: []` supplies zero rule slots. A `PrometheusRule` with `spec.groups: []` still occupies one. A wholly blank render, an unreadable file or an invalid rule or list returns exit 2. [Removed rule report](demo/kubernetes/removed-rule.md) · [Edited rule report](demo/kubernetes/current-rules-drift.md) · [Run the demo](https://github.com/cynkai/incident-to-promtool/actions/workflows/payment-demo.yml)

### Run the demos from a clone

On Linux x64 the Bash demo downloads and verifies a pinned `promtool` when needed. Set `PROMTOOL=/path/to/promtool` to use a specific executable.

```sh
git clone --branch v0.25.0 https://github.com/cynkai/incident-to-promtool.git
cd incident-to-promtool
bash scripts/demo.sh
```

Run `bash scripts/demo.sh --timing` for the same offline payment replay with a seven-minute firing deadline. [Payment timing demo](#발화-기한-예제)

Run `bash scripts/demo.sh --recovery` for the payment queue recovery example. It succeeds when it reproduces the expected difference between the two rules. [Alert recovery example](#경보-해제-기한)

Run `bash scripts/demo.sh --coverage` to replay two bundles. The proposed rule passes all four alert checkpoints. In `sparse.zip`, the samples at 00:00:30 and 00:01:30 UTC on 2025-01-01 are 60 seconds apart, exceeding the 45-second limit. The demo succeeds when it reproduces that failure. Add `--output-dir ./coverage-example` to keep the inputs and reports for offline replay. [Bundle coverage demo](#번들-표본-검사-예제)

### Check a rule change in CI

Use `timeline` to compare an alert across Git revisions. The GitHub Action can enforce quiet periods, firing and recovery deadlines, first-firing delay limits, refire limits and [limits on simultaneous and distinct alert instances](#count-distinct-alert-instances) from a committed policy. [GitHub Action timing policy](#발화-지연-정책)

When a rule change fails replay, GitHub Checks shows the failed checkpoint, timing limit, [alert rule coverage](#catch-a-renamed-alert) or sample coverage check. The report includes a replay command pinned to the same Git commits. If CI generated the fixture, set `archive-working-inputs: 'true'` and save `replay.sh` and `working-inputs.zip` together. From a clone with the recorded commits, run `sh /path/to/replay.sh` to reproduce the check with the original samples. [Pull request checks](#github-actions에서-pr-검사) · [Save CI-generated fixtures](#ci에서-생성한-입력까지-보관하기)

Use `verify-bundle --bundle-dir incidents` to check every committed ZIP under a directory. Add `--changed-since REF` to check bundles added or changed since a baseline commit. For large batches, the GitHub Action shows failures first in the step summary and provides the full report through `report-path`. [Directory verification](#git-디렉터리에서-번들-찾기) · [PR workflow](#pr에서-새-번들-검증)

Hash and sample checks work without `promtool`. To run the archived tests too, add `--replay` to `verify-bundle` or set `replay: 'true'` on the `verify-bundle` Action. Install `promtool` on the runner's `PATH` or specify its location with `--promtool` on the CLI or `promtool-path` in the Action. Replay works with multiple ZIPs, Git revisions, coverage checks, JSON and JUnit reports. A failed check returns **1**. An invalid bundle or execution error returns **2**.

Commit a fixture for your own incident, compare rule changes between Git refs, and add the same check to CI. Detailed examples are available in Korean. [Capture an incident](#내-prometheus로-실행) · [Plan capture selectors](#캡처할-시계열-계획) · [Raw metric snapshot](#원본-시계열-스냅샷) · [Bundle an incident](#장애-재현-번들) · [Inspect sample gaps](#시계열-표본-간격-확인) · [Alertmanager webhook](#alertmanager-웹훅으로-기대-동작-만들기) · [Native Prometheus rules](#룰-변경-전후-비교) · [Git ref comparison](#git-커밋으로-비교) · [Kubernetes PrometheusRule](#kubernetes-prometheusrule로-테스트) · [GitHub Action](#github-actions에서-pr-검사)

For Kubernetes manifests, install the `kubernetes` extra with `python3 -m pip install 'incident-to-promtool[kubernetes] @ https://github.com/cynkai/incident-to-promtool/archive/refs/tags/v0.25.0.zip'`.

## 장애 기록으로 promtool 테스트 만들기

[CLI를 설치](#install-the-cli-from-github)하고 [예제 ZIP](https://github.com/cynkai/incident-to-promtool/archive/refs/tags/demo-record-v0.25.0.zip)을 푼 폴더나 저장소의 `demo/record/`에서 실행하세요. 저장해 둔 Prometheus 응답과 기준 룰만 있으면 됩니다.

```sh
incident-to-promtool record --matrix incident.matrix.json --rule-file before.rules.yml \
  --alertname QueueBacklog --output second.test.yml --summary-format json > second.json
```

`record`가 첫 표본부터 마지막 표본까지 각 평가 시점의 기댓값을 채우고 `promtool`로 검증한 뒤 저장합니다. 생성된 파일은 [예제 테스트](demo/record/queue.test.yml)와 바이트 단위로 같습니다. Python 없이 결과만 확인하려면 `promtool test rules queue.test.yml`을 실행하세요.

```sh
incident-to-promtool compare second.test.yml --capture-summary second.json \
  --before before.rules.yml --after after.rules.yml
```

큐 크기의 2분 평균으로 파드를 고르는 기준 룰은 **6개 시점을 모두 통과**합니다. 순간값을 쓰면 **2분과 3분**에 발화 대상이 달라져 **4개만 통과**하고 `compare`가 종료 코드 `1`을 반환합니다. [차트](demo/record/timeline.svg) · [비교 보고서](demo/record/review.md) · [직접 고른 네 시점에서 차이를 놓친 이유](#장애-전체의-고유-경보-인스턴스-수-제한)

설치한 CLI로 아래 명령을 실행하면 같은 예제와 보고서를 오프라인에서 만들 수 있습니다.

```sh
incident-to-promtool demo --record --output-dir recorded
cd recorded
promtool test rules queue.test.yml
```

Linux x64의 저장소 루트에서는 `bash scripts/demo.sh --record --output-dir recorded`로 재생할 수 있습니다. Python 3.10 이상이 필요하고, `promtool`이 없으면 스크립트가 내려받아 검증합니다. 포크에서는 **Actions → Payment replay demo → Run workflow → record**를 선택해 `payment-queue-record`를 내려받으세요.

### ZIP 하나로 장애 재현하기

테스트 파일을 옮기거나 기준 룰을 수정한 뒤에도 기록 당시의 룰을 재생하려면 `record`에서 `--output` 대신 `--bundle`을 사용하세요. 앞의 예제 폴더에서 실행합니다.

```sh
incident-to-promtool record --matrix incident.matrix.json --rule-file before.rules.yml \
  --alertname QueueBacklog --bundle my-incident.zip
incident-to-promtool verify-bundle my-incident.zip --replay
incident-to-promtool compare-bundle my-incident.zip --after after.rules.yml
```

동료는 CLI와 `promtool`만 설치하면 받은 ZIP을 풀지 않고도 기준 룰을 재생할 수 있습니다. 두 번째 명령은 매니페스트의 해시를 모두 확인한 뒤 ZIP에 담긴 룰로 테스트를 실행합니다. 기준 룰은 **6개 시점을 모두 통과**합니다. 마지막 명령은 같은 표본으로 수정 룰을 비교합니다. 수정 룰은 **4개만 통과**하므로 종료 코드는 `1`입니다.

첫 단계를 건너뛰려면 두 번째와 세 번째 명령에서 `my-incident.zip` 대신 [예제 ZIP](https://github.com/cynkai/incident-to-promtool/archive/refs/tags/demo-record-v0.25.0.zip) 안의 `recording.zip`을 사용하세요. 포크에서 **Actions → Payment replay demo → Run workflow → portable**을 선택하면 `payment-queue-portable`에도 같은 예제가 들어 있습니다.

[번들](#장애-재현-번들)에는 룰 파일 전체와 원본 표본, 테스트의 라벨과 주석이 들어갑니다. 공유 전에는 민감한 값이 있는지 확인하세요. 해시는 내부 파일의 일치 여부만 확인하므로 재생 전에는 출처를 별도로 확인하세요.

### 공유 전 라벨 값 가리기

실제 파드 이름을 `masked-0001` 같은 별칭으로 바꿔도 같은 문제를 재현할 수 있습니다. [예제 ZIP](https://github.com/cynkai/incident-to-promtool/archive/refs/tags/demo-record-v0.25.0.zip)을 푼 폴더에서 실행하세요. 앞 단계에서 만든 파일을 쓰려면 `recording.zip`을 `my-incident.zip`으로 바꾸세요.

```sh
incident-to-promtool redact-bundle recording.zip --list-labels
incident-to-promtool redact-bundle recording.zip --label pod --output shared.zip
incident-to-promtool compare-bundle shared.zip --after after.rules.yml
```

값을 가려도 기준 룰은 **6개 시점을 모두 통과**합니다. 마지막 명령은 수정 룰이 **2분과 3분**에 다른 파드를 고르는 문제를 그대로 잡아냅니다. **4개만 통과**하므로 종료 코드는 `1`입니다.

- `--list-labels`는 `promtool` 없이 라벨 이름과 개수, 룰 파일 수, 주석 수, 외부 URL 포함 여부를 보여 줍니다. 실제 값은 출력하지 않습니다. 예제의 시계열 3개와 예상 경보 4개에는 서로 다른 `pod` 값이 총 3개 있습니다.
- 여러 라벨을 가리려면 `--label`을 반복하세요. 입력 시계열, 예상 경보, 외부 라벨에서 선택한 값이 같으면 같은 별칭을 씁니다. 빈 값은 유지합니다. 펼쳐진 주석에 그대로 들어간 값도 바꿉니다. ZIP에는 대응표를 저장하지 않습니다. `__name__`과 `alertname`은 예약어입니다.
- 새 ZIP을 저장하기 전에 해시를 모두 확인하고 원본과 라벨을 가린 테스트를 각각 `promtool`로 재생합니다. 실행 파일은 `--promtool PATH`로 지정합니다. 두 `redact-bundle` 명령 모두 `--format json`을 지원하며, 저장 결과에는 새 ZIP의 SHA-256도 포함됩니다.

`redact-bundle`은 성공하면 `0`으로 종료합니다. 출력 파일이 이미 있거나 지정한 라벨이 없거나 값이 모두 비었거나 재생 결과가 다르면 새 ZIP을 만들지 않고 `1`로 종료합니다. 선택한 값이 룰, 메타데이터, 다른 라벨이나 외부 URL에 남아 있어도 마찬가지입니다. 이 예제에서 `service`를 가리려고 하면 해당 값이 룰 그룹 이름에도 들어 있어 중단됩니다. 입력 형식이나 실행 오류는 `2`입니다.

**공유 전에 `shared.zip`을 검토하세요.** 같은 입력에는 같은 별칭을 사용합니다. 룰 파일 전체와 표본 값, 시각, 나머지 라벨, URL은 그대로 남습니다. 주석 등에는 인코딩하거나 가공한 식별자가 남아 있을 수 있습니다.

예제에는 `masked.zip`과 보고서가 들어 있습니다. 포크에서는 **Payment replay demo → Run workflow → redact**를 선택해 `payment-queue-redact`를 내려받으세요.

### Prometheus에서 직접 기록하기

서버 주소와 룰 파일, 경보 이름, 메트릭 선택자를 서비스에 맞게 바꾸고 서버에 해당 표본이 남아 있는 기간을 지정하세요. 운영 룰의 평가 간격에 맞추고 범위 쿼리와 `for` 조건에 필요한 만큼 장애 전 표본도 포함하세요.

```sh
incident-to-promtool record --prometheus-url http://localhost:9090 \
  --start 2025-01-01T00:00:00Z --end 2025-01-01T00:05:00Z --evaluation-interval 1m \
  --rule-file before.rules.yml --alertname QueueBacklog --selector queue --output live.test.yml
```

원본 메트릭 선택자마다 `--selector`를 반복하세요. [planner 추가 패키지](#record-directly-from-prometheus)를 설치한 뒤 `--selector queue`를 `--auto-selectors`로 바꾸면 경보와 관련 기록 룰의 PromQL 식을 해당 서버의 `/api/v1/parse_query`로 보내 필요한 선택자를 찾습니다. 관련 룰 파일을 모두 지정하세요. 동적 메트릭 이름, 템플릿 내부 쿼리, 후보 룰에만 필요한 메트릭은 선택자를 직접 지정하세요. [선택자 분석 범위](#캡처할-시계열-계획) · [Prometheus 인증](#prometheus-인증)

### 기록 범위와 조건 정하기

- 설정 파일 없이 실행하려면 `--rule-file`을 하나 이상 지정하세요. `--alertname`을 반복하면 여러 경보를 선택할 수 있고 각각 한 번 이상 발화해야 합니다. [review 추가 패키지](#catch-a-renamed-alert)를 설치하면 `--all-alerts`로 전체 경보를 선택하거나 `--allow-silent`로 룰이 존재하는지 확인한 뒤 조용한 구간도 기록할 수 있습니다.
- `/api/v1/query`에 범위 선택자를 보내 얻은 원본 응답마다 `--matrix`를 반복하세요. 설정 파일 없이 실행할 때는 `--matrix -`로 표준 입력에서 JSON 응답 하나를 읽을 수 있습니다. 파일 입력과 함께 써도 됩니다.
- 기본 구간은 모든 입력에서 가장 이른 표본부터 가장 늦은 표본까지입니다. 표본 시각이 하나뿐이거나 구간을 직접 정할 때, 서버에서 조회할 때는 시간대가 포함된 `--start`와 `--end`를 함께 지정하세요.
- `--evaluation-interval`의 기본값은 `1m`, `--sample-interval`은 `auto`입니다. 기본 설정은 표본 시각을 보존하고 빈칸을 채우지 않습니다. 시작부터 종료 시각 이내의 마지막 평가까지 기록하며 기존 조건을 포함해 경보 이름과 시점의 조합은 최대 1만 개입니다.
- 기존 `expectations`를 유지하거나 외부 라벨 또는 [그룹 평가 순서](#replay-rule-group-order)를 지정하려면 `record record.json`처럼 [설정 파일](demo/record/record.json)을 사용하세요. 이때 구간과 간격, 선택자는 설정 파일에만 지정합니다. 기존 조건은 모두 검증하고 테스트에 유지합니다.

[`second.json`의 캡처 요약](#캡처-요약-json)에서 `recording.alerts`는 발화 상태였던 평가 횟수와 처음·마지막 시각을, `recording.rule_files`는 기준 룰 파일별 경로와 SHA-256 해시를 보여 줍니다. 기준 룰이 의도대로 동작했는지 검토하고, 공유 전에는 표본과 라벨, 펼쳐진 주석에 민감한 값이 있는지 확인하세요.

## 결제 장애 예제 실행

설치한 CLI에서 `incident-to-promtool demo --output-dir payment-demo`를 실행하면 합성 결제 장애에서 `PaymentErrorsHigh`가 언제 발화하는지 볼 수 있습니다. 필요한 시계열과 룰은 패키지에 들어 있습니다. 재생 시작부터 10분 동안 기준 룰(`for: 6m`)은 기대 동작 두 개 중 하나를 충족하고 `9m30s`에 처음 발화합니다. 기본 후보(`for: 2m`)는 두 개 모두 충족하고 `5m30s`에 발화해 `7m` 기한을 지킵니다. [CLI 설치](#install-the-cli-from-github)

이 룰의 평가 간격은 30초입니다. 아래 첫 번째 후보는 정확히 `7m`에 발화합니다. 대기 시간을 1초 늘린 두 번째 후보는 다음 평가 시점인 `7m30s`에 발화해 종료 코드 `1`과 실패 보고서를 남깁니다.

```sh
incident-to-promtool demo --candidate-for 3m30s --output-dir payment-on-time
incident-to-promtool demo --candidate-for 3m31s --output-dir payment-late
```

각 출력 디렉터리는 새 경로여야 합니다. 안에는 시나리오와 시계열 원본(`demo.json`, `incident.matrix.json`), 두 룰(`before.rules.yml`, `after.rules.yml`), 테스트와 캡처 요약(`payment.test.yml`, `capture.json`), 결과(`review.md`, `review.json`, `review.xml`)가 저장됩니다. `after.rules.yml`을 수정한 뒤 같은 입력과 발화 기한으로 다시 검사할 수 있습니다. 실행 파일을 직접 지정하려면 `--promtool /경로/promtool`을 추가하세요.

```sh
cd payment-late
incident-to-promtool compare payment.test.yml --capture-summary capture.json \
  --before before.rules.yml --after after.rules.yml \
  --timeline-alertname PaymentErrorsHigh --timeline-end 10m --timeline-fire-by 7m
```

### 저장소에서 예제 실행

저장소 루트에서 `bash scripts/demo.sh`로 데모를 실행하거나 아래 단계를 차례로 실행할 수 있습니다. 수동 실행에는 Python 3.10 이상과 `promtool` 3.9 이상이 필요합니다. 예제는 `alarm-study`의 결제 장애에서 착안한 합성 데이터입니다. [alarm-study](https://github.com/cynkai/alarm-study)

```sh
mkdir -p demo/generated
python3 incident_to_promtool.py demo/demo.json \
  --matrix demo/incident.matrix.json --rule-file demo/before.rules.yml \
  --output demo/generated/before.test.yml
promtool test rules demo/generated/before.test.yml
# FAIL — 장애 시작 5분 시점에 PaymentErrorsHigh가 아직 발화하지 않음

python3 incident_to_promtool.py demo/demo.json \
  --matrix demo/incident.matrix.json --output demo/generated/after.test.yml
promtool test rules demo/generated/after.test.yml
# SUCCESS — 장애 이전에는 조용하고, 시작 5분 시점에는 발화 중
```

`for`를 6분에서 2분으로 바꾸면 이 데이터에서 최초 발화가 장애 시작 후 7분 30초에서 3분 30초로 앞당겨집니다. 다시 생성할 때는 새 출력 경로를 사용하세요.

### 발화 기한 예제

```sh
bash scripts/demo.sh --timing
```

저장소에 있는 `demo/timing.incident.json`과 `demo/timing.policy.json`을 사용해, 같은 합성 결제 시계열에서 두 후보를 원래 룰과 각각 비교합니다. 두 후보 모두 체크포인트 `2/2`를 충족하고 기준 대비 지연 허용치 `0s`를 통과합니다. 원래 룰은 테스트 시작 `9m30s`에 발화해 `7m` 기한을 넘깁니다. 수정 룰은 `5m30s`에 발화해 기한을 충족합니다.

스크립트는 두 결과를 재현하면 `0`으로 종료하며 표준 출력에 두 비교를 담은 Markdown 요약을 남깁니다. 같은 파일로 수정 룰의 전체 Markdown과 JSON을 보려면 아래 명령을 실행합니다. [발화 지연 정책](#발화-지연-정책)

```sh
mkdir -p demo/generated
python3 incident_to_promtool.py demo/timing.incident.json \
  --matrix demo/incident.matrix.json --output demo/generated/payment-timing.test.yml
python3 incident_to_promtool.py compare demo/generated/payment-timing.test.yml \
  --before demo/before.rules.yml --after demo/after.rules.yml \
  --timeline-policy demo/timing.policy.json --json-report demo/generated/timing-review.json
```

### 번들 표본 검사 예제

```sh
bash scripts/demo.sh --coverage
```

두 결제 번들 모두 `payment_http_requests_total`을 요구하며 수정 룰은 체크포인트 `4/4`를 충족합니다. `complete.zip`은 최대 공백이 `30s`로 `30s` 제한을 충족합니다. `sparse.zip`에서는 표본 하나가 빠져 2025년 1월 1일 UTC 00:00:30부터 00:01:30까지 표본 간격이 `60s`로 벌어집니다. 허용 한도는 `45s`입니다. 스크립트는 이 결과를 확인하면 `0`으로 종료합니다. [번들별 표본 검사 정책](#번들별-표본-검사-정책)

`--output-dir`에 새 디렉터리를 지정하면 `complete.zip`, `sparse.zip`, `coverage.policy.json`, `candidate.rules.yml`과 리포트 `review.md`, `review.json`, `review.xml`을 저장합니다.

```sh
bash scripts/demo.sh --coverage --output-dir ./coverage-example
```

내보낸 ZIP의 해시와 원본 표본 정책은 Python CLI로 한 번에 검사할 수 있습니다. [번들 일괄 검증](#여러-번들-검증)

설치한 CLI와 `PATH`에 있는 `promtool`로 내보낸 파일을 오프라인에서 다시 실행할 수 있습니다. 아래 `compare-bundle`은 `sparse.zip`의 간격 검사 실패를 보고하고 `1`로 종료합니다. [CLI 설치](#install-the-cli-from-github)

```sh
cd coverage-example
incident-to-promtool compare-bundle complete.zip sparse.zip \
  --after candidate.rules.yml --bundle-coverage-policy coverage.policy.json \
  --json-report replay.json --junit-report replay.xml > replay.md
```

같은 디렉터리에서 `sparse.zip`의 제한을 `60s`로 바꾼 정책을 만들어 다시 비교하면 두 번들 모두 통과합니다.

```sh
sed 's/"45s"/"60s"/' coverage.policy.json > coverage-60s.policy.json
incident-to-promtool compare-bundle complete.zip sparse.zip \
  --after candidate.rules.yml --bundle-coverage-policy coverage-60s.policy.json \
  --json-report replay-60s.json --junit-report replay-60s.xml > replay-60s.md
```

## 룰 변경 전후 비교

앞에서 생성한 테스트의 시계열과 기대 동작을 그대로 사용해 두 룰을 오프라인으로 검증합니다. 리포트는 표준 출력으로 나오므로 파일에 저장해 PR에 붙일 수 있습니다.

```sh
python3 incident_to_promtool.py compare demo/generated/after.test.yml \
  --before demo/before.rules.yml --after demo/after.rules.yml > demo/generated/review.md
```

비교 입력은 이 CLI가 JSON 문법으로 생성한 `.test.yml` 파일입니다. 파일을 하나 지정하거나 여러 장애 파일을 이어서 지정할 수 있습니다. 같은 파일은 한 번씩 지정합니다. 리포트에는 전체 검사 건수와 장애별 검사 건수, 기대 동작과 달랐던 결과가 표시됩니다. 의존 룰 파일은 `--before`와 `--after`를 각각 반복해서 지정하세요. `--promtool /path/to/promtool`로 실행 파일을 지정할 수 있습니다.

기본 `--gate strict`에서는 수정 룰이 모든 체크포인트를 통과해야 합니다. `--gate regressions`에서는 기존 룰에서 통과하고 수정 룰에서 실패한 체크포인트가 있을 때 체크포인트 검사가 실패합니다. 같은 검사는 테스트 파일, 테스트 그룹, 알람 이름, 테스트 시작부터의 평가 시점으로 식별합니다.

리포트에는 게이트 결과와 새로 실패한 검사(`Newly failed`), 다시 통과한 검사(`Fixed`), 여전히 실패하는 검사(`Still failing`)가 표시됩니다. `regressions`에서 게이트를 통과해도 기존 실패는 리포트에 남습니다. 종료 코드는 게이트 통과 `0`, 게이트 실패 `1`, 입력 또는 `promtool` 실행 오류 `2`입니다. 실행 오류는 두 모드 모두 로그에 표시됩니다.

캡처 요약을 보관했다면 `--capture-summary PATH`로 비교에 사용할 테스트 파일이 생성 당시와 같은지 검증할 수 있습니다. 이 옵션을 쓸 때는 위치 인자로 지정한 테스트 파일마다 하나씩, 같은 순서로 요약을 지정합니다. v1 요약의 `fixture_sha256`을 테스트 파일 바이트의 SHA-256과 대조합니다. 요약이 유효하지 않거나 해시가 다르면 `promtool` 실행 전에 종료 코드 `2`를 반환합니다. [캡처 요약 JSON](#캡처-요약-json)

### 경보 이름 변경과 테스트 누락 검사

`QueueBacklog`를 `CheckoutQueueBacklog`로 바꿔도 0분과 4분의 무발화 체크포인트는 모두 통과합니다. 2분에 큐가 잠깐 밀리지만 `for: 2m` 조건을 채우지 못해 4분까지 발화하지 않습니다. 이때 `--alert-coverage all`을 쓰면 기존 이름의 룰이 사라졌고 새 이름을 검사하는 테스트도 없다는 사실을 함께 확인할 수 있습니다. [검사 보고서](demo/missing_rule/review.md)

[`review` 옵션으로 CLI와 PyYAML 설치](#catch-a-renamed-alert) 후 다음 명령을 실행합니다.

```sh
incident-to-promtool demo --missing-rule --output-dir missing-demo
cd missing-demo
incident-to-promtool compare queue.test.yml --before before.rules.yml --after after.rules.yml \
  --capture-summary capture.json --timeline-alertname QueueBacklog --timeline-end 4m \
  --timeline-quiet-through 4m --alert-coverage all
```

데모는 누락을 재현하면 `0`, 위 비교는 누락을 검출해 `1`로 종료합니다. `compare`, `compare-candidates`, `compare-bundle`에서 후보별로 모든 입력의 체크포인트를 모아 경보 이름을 정확히 대조합니다. 기록 룰은 제외합니다.

| `--alert-coverage` | 통과 조건 |
| --- | --- |
| `referenced` | 체크포인트에 등장하는 모든 경보 이름이 후보 룰에 있습니다. |
| `all` | `referenced` 조건을 만족하고 후보의 모든 경보 이름에 체크포인트가 있습니다. |
| `positive` | `all` 조건을 만족하고 각 이름에 발화를 기대하는 체크포인트가 하나 이상 있습니다. |

이 검사는 `--gate regressions`에서도 독립적으로 실패할 수 있습니다. 같은 이름을 쓰는 룰이나 인스턴스가 여러 개여도 이름별로 한 번 판정합니다. 인스턴스별 동작은 [라벨을 지정한 발화 검사](#리전별-발화-시점-검사)로 확인합니다.

`missing-demo`에서 두 룰 파일의 순서를 바꿔 원래 이름을 복원하고, **7분**에 경보가 울려야 하는 두 번째 장애를 함께 재생합니다. 이름을 바꾼 룰은 **4/5**, 복원한 룰은 **5/5**를 통과합니다.

```sh
incident-to-promtool demo --quiet --output-dir sustained > /dev/null
incident-to-promtool compare queue.test.yml sustained/queue.test.yml \
  --capture-summary capture.json --capture-summary sustained/capture.json \
  --before after.rules.yml --after before.rules.yml --alert-coverage positive
```

포크한 저장소의 [Payment replay demo](https://github.com/cynkai/incident-to-promtool/actions/workflows/payment-demo.yml)에서 **Run workflow → missing-rule**을 선택하면 두 비교를 모두 실행할 수 있습니다.

### 한 장애에서 여러 후보 룰 비교

`compare-candidates`는 하나 이상의 장애 fixture에 기준 룰을 한 번 실행하고, 같은 체크포인트와 타이밍 조건으로 후보를 차례로 검사합니다. 예를 들어 결제 예제에서 만든 `payment-on-time/`과 `payment-late/`가 나란히 있다면 다음처럼 실행합니다.

```sh
cd payment-on-time
incident-to-promtool compare-candidates payment.test.yml --capture-summary capture.json \
  --before before.rules.yml \
  --candidate on-time after.rules.yml --candidate late ../payment-late/after.rules.yml \
  --timeline-alertname PaymentErrorsHigh --timeline-end 10m --timeline-fire-by 7m \
  --json-report candidates.json --junit-report candidates.xml
```

재생 시작 후 `on-time`은 7분에 발화해 체크포인트 2개를 모두 충족합니다. `late`는 7분 30초에 발화해 1개만 충족합니다. JSON의 `candidates[].comparison`에는 각 후보의 일반 `compare` 보고서가 들어가고, JUnit에는 어느 후보의 검사가 실패했는지 표시됩니다.

Markdown 보고서는 후보별 첫 차단 체크포인트와 첫 차단 타이밍 검사를 따로 표시합니다. 타이밍 항목에는 해당 fixture, 알람, 그룹, 설정한 한계와 관측값이 함께 나옵니다.

자기 룰을 비교할 때는 `--candidate 이름 파일`을 후보마다 지정합니다. 예를 들어 한 후보가 recording rule과 alert rule을 함께 사용한다면 `--candidate tuned recording.yml --candidate tuned alert.yml`로 두 파일을 묶습니다. 기준 룰도 파일이 여러 개면 `--before`를 반복합니다. Kubernetes `PrometheusRule`에는 `--rule-format kubernetes`를 사용합니다. 여러 fixture의 발화 조건은 `--timeline-policy`로 지정할 수 있습니다.

CI에서 보관한 `working-inputs.zip`과 `review.json`이 있다면 같은 명령에 `--fixture-inputs-archive working-inputs.zip --fixture-inputs-manifest review.json`을 추가합니다. fixture·캡처 요약·타이밍 정책 인자는 CI에 기록된 경로와 순서로 지정합니다. CLI는 ZIP에서 입력을 읽고 해시를 검증하므로, 원래 작업 디렉터리를 복원하지 않고도 새 후보 룰을 검사할 수 있습니다. [CI 입력 보관 방법](#ci에서-생성한-입력까지-보관하기)

작업 트리에서 `--fixture-inputs-sha256 record --json-report candidates.json`으로 비교했다면 `pack-inputs candidates.json --output working-inputs.zip`으로 그 입력을 보관할 수 있습니다.

기본값 `--gate strict`에서는 모든 후보가 체크포인트와 지정한 타이밍 및 경보 이름 검사를 통과하면 `0`입니다. 한 후보가 조건을 어겨도 나머지 후보를 평가하고 전체 결과와 종료 코드 `1`을 반환합니다. `--gate regressions`에서는 체크포인트 중 새로 실패한 항목을 판정에 사용합니다. 잘못된 입력이나 룰 실행 오류는 `2`로 종료합니다.

#### 같은 룰에서 경보 유지 시간 비교

한 경보의 `keep_firing_for`만 바꾸어 검사할 때는 기준 룰 파일 한 벌이면 됩니다. 다음 예제는 결제 큐 장애의 동일한 시계열을 네 번의 후보 검사에 사용합니다. 원본 룰은 보존되며, 재생에 사용한 값과 각 후보의 결과가 보고서에 남습니다.

```sh
python3 -m pip install 'incident-to-promtool[sweep] @ https://github.com/cynkai/incident-to-promtool/archive/refs/tags/v0.25.0.zip'
incident-to-promtool demo --flapping --output-dir queue-sweep
cd queue-sweep
incident-to-promtool compare-candidates queue.test.yml --capture-summary capture.json \
  --before baseline.rules.yml --vary-alert PaymentQueueBacklog \
  --keep-firing-for 0s --keep-firing-for 1m --keep-firing-for 2m --keep-firing-for 4m \
  --timeline-end 12m --timeline-fire-by 2m --timeline-resolve-by 9m --timeline-max-refires 0 \
  --json-report sweep.json --junit-report sweep.xml
```

| 검사한 값 | 재발화 | 최종 해제 | 결과 |
| --- | --- | ---: | --- |
| `0s` | 5분에 1회 | 7분 | 재발화 한도 초과 |
| `1m` | 0회 | 8분 | 통과 |
| `2m` | 0회 | 9분 | 통과 |
| `4m` | 0회 | 11분 | 해제 기한 초과 |

네 후보 모두 2분에 발화하고 체크포인트 3개를 통과합니다. Markdown과 JSON의 `sweep.passing_values`는 지정한 모든 검사를 통과한 값(`1m`, `2m`)을 입력 순서로 보여줍니다. 후보 두 개가 실패했으므로 비교 명령의 종료 코드는 `1`입니다. 여기에 `--keep-firing-for 2m1ms`를 추가하면 해제가 9분에서 다음 평가 시점인 10분으로 넘어갑니다. 여러 장애의 fixture를 한꺼번에 지정하면 각 후보가 모든 fixture에서 선택한 조건을 충족해야 통과합니다.

자기 룰을 검사할 때는 fixture와 `--before` 경로를 바꾸고 `--vary-alert`에 정확한 경보 이름을 넣으세요. 의존 룰 파일은 `--before`를 반복해 추가합니다. 대상 경보는 전체 기준 룰에서 한 번만 정의돼 있어야 합니다. Kubernetes 매니페스트에는 `--rule-format kubernetes`를 지정합니다. `--timeline-end` 등 개별 타이밍 조건은 기본으로 `--vary-alert`의 경보를 검사하며, 다른 경보에 미치는 영향은 `--timeline-alertname`으로 선택할 수 있습니다. `1m`과 `60s`처럼 표기가 달라도 시간이 같은 후보를 함께 넣으면 입력 오류(`2`)입니다.

두 장애를 함께 비교하려면 `incident-to-promtool demo --sweep --output-dir two-incidents`를 실행하세요. 두 번째 장애에서는 큐가 정상화된 뒤 경보가 4분까지 해제돼야 합니다. `1m`은 정확히 4분에 해제되고 `2m`은 5분에 해제돼, 기본 후보 네 개 중 **두 기록을 모두 통과하는 값은 `1m`**입니다. GitHub의 **Payment replay demo → Run workflow → sweep**에서도 같은 예제를 실행할 수 있습니다. `keep_firing_for_values`에 공백으로 구분한 값을 입력해 후보를 바꿀 수 있습니다. [두 장애의 정책](demo/recovery/sweep.policy.json) · [GitHub에서 실행](https://github.com/cynkai/incident-to-promtool/actions/workflows/payment-demo.yml)

데모는 비교를 완료하면 성공하며, 실패한 후보도 실행 요약과 `payment-queue-sweep` 아티팩트에 남깁니다. 아티팩트를 푼 디렉터리에서는 아래 명령으로 같은 비교를 다시 실행할 수 있습니다.

```sh
incident-to-promtool compare-candidates queue.test.yml recovery.test.yml --before baseline.rules.yml \
  --capture-summary capture.json --capture-summary recovery.capture.json --timeline-policy sweep.policy.json \
  --vary-alert PaymentQueueBacklog --keep-firing-for 0s --keep-firing-for 1m \
  --keep-firing-for 2m --keep-firing-for 4m
```

#### 경보 발화와 유지 시간을 함께 비교

`for`는 조건이 참인 채로 얼마 동안 지속되어야 발화하는지 정합니다. `keep_firing_for`는 조건이 거짓이 된 뒤에도 경보를 얼마나 유지할지 정합니다. 두 설정을 함께 검사하려면 각각의 후보 값을 반복해서 지정하세요. 위 Quickstart를 실행한 위치에서 다음 명령으로 저장한 입력을 다시 검사할 수 있습니다.

```sh
cd queue-review
incident-to-promtool compare-candidates queue.test.yml recovery.test.yml spike.test.yml \
  --capture-summary capture.json --capture-summary recovery.capture.json --capture-summary spike.capture.json \
  --before baseline.rules.yml --vary-alert PaymentQueueBacklog --timeline-policy sweep.policy.json \
  --for 0s --for 1m --for 2m --keep-firing-for 0s --keep-firing-for 1m --keep-firing-for 2m
```

이 예제는 큐가 잠깐 줄었다 다시 차는 장애, 정상화 뒤 큐가 낮게 유지되는 장애, 평가 한 번 만에 사라지는 급증을 재생합니다. 기준 룰을 한 번 실행한 뒤 후보 9개를 검사합니다. **`for: 1m`, `keep_firing_for: 1m`** 조합만 세 기록의 조건을 모두 충족합니다. Markdown 첫 표에서 통과한 조합을 찾고, 아래 표에서 실패한 체크포인트와 실제 발화·해제 시간을 확인할 수 있습니다.

두 옵션을 함께 쓰면 JSON의 `sweep.passing_combinations`에 통과한 값 쌍이 들어갑니다. 한 옵션만 쓰면 `sweep.passing_values`에 그 필드의 통과 값이 들어갑니다. GitHub의 **Payment replay demo → Run workflow → sweep**에서 같은 세 장애를 실행하려면 `for_values`와 `keep_firing_for_values`에 각각 `0s 1m 2m`를 입력하세요.

#### 통과한 룰을 YAML로 가져오기

`compare-candidates`에 `--export-passing passing-rules.zip`을 추가하면 지정한 조건을 통과한 각 후보의 룰 파일을 저장합니다. 일부 후보가 실패해 비교의 종료 코드가 `1`이어도 통과한 후보는 ZIP에 남습니다. 전부 실패하면 후보 목록은 비어 있습니다. `--gate regressions`를 사용한 경우에는 기존 체크포인트 실패가 남아 있어도 새 실패가 없고 지정한 타이밍 및 경보 이름 검사를 통과한 후보가 포함됩니다.

아래 명령은 `queue-review/`에서 실행합니다. 후보가 하나면 이름을 생략할 수 있습니다.

```sh
incident-to-promtool export-candidate passing-rules.zip --list
incident-to-promtool export-candidate passing-rules.zip \
  --candidate 'for=1m, keep_firing_for=1m' --output-dir selected
incident-to-promtool compare queue.test.yml recovery.test.yml spike.test.yml \
  --before baseline.rules.yml --after selected/rules-1.yml \
  --capture-summary capture.json --capture-summary recovery.capture.json --capture-summary spike.capture.json \
  --timeline-policy sweep.policy.json
```

이름으로 지정한 후보(`--candidate`)도 같은 방식으로 보관할 수 있습니다. 꺼낸 파일은 평가에 사용한 순서대로 `rules-1.yml`, `rules-2.yml`처럼 저장됩니다. Kubernetes `PrometheusRule`을 입력했다면 결과는 `promtool`이 검사한 네이티브 Prometheus 룰 형식입니다. CLI는 선택한 룰 파일마다 ZIP에 기록된 SHA-256을 확인한 뒤 새 디렉터리에 저장합니다.

**검토자에게 통과 근거까지 전달하려면** 비교 시 `--export-passing passing-rules.zip --include-evidence`를 지정하세요. ZIP에 선택한 후보별로 원래 Markdown·JSON 보고서가 들어갑니다. 보고서에는 fixture 경로, 체크포인트 결과, 실행 시 지정한 타이밍 조건과 측정값이 담깁니다. 기존 실패를 허용하는 `regressions` 게이트에서는 남아 있는 실패의 진단과 레이블도 함께 전달됩니다.

```sh
incident-to-promtool export-candidate passing-rules.zip --explain
incident-to-promtool export-candidate passing-rules.zip --explain --format json
incident-to-promtool export-candidate passing-rules.zip --output-dir review-copy --include-evidence
```

`--explain`은 선택한 룰과 요청한 보고서의 SHA-256을 확인하고 저장된 결과를 출력합니다. 원본 장애 기록이나 `promtool`이 없는 곳에서도 사용할 수 있습니다. `review-copy/`에는 룰과 함께 `review.md`, `review.json`이 저장됩니다. 기존 룰 전용 ZIP(v1)은 목록 조회와 YAML 추출을 지원합니다. `--include-evidence`를 추가하면 보고서도 저장됩니다.

#### 통과한 후보를 새 장애에서 재검사

`compare-candidates --from-passing ZIP`은 ZIP에 보관된 후보를 새 fixture와 이번 실행의 조건으로 검사합니다. `--before`에는 현재 기준 룰을 지정합니다. 룰 전용 ZIP(v1), 판정 보고서를 담은 ZIP(v2), 기준 룰까지 보관한 ZIP(v3)을 모두 읽습니다. 이전 실행의 타이밍 제한을 이번 장애에서도 쓰려면 `--timeline-policy` 또는 개별 타이밍 조건을 지정하세요. 기본 체크포인트 게이트는 `strict`입니다.

다음 예제는 `demo --holdout`이 저장한 `queue-holdout/`에서 실행합니다. 첫 두 장애에서 통과한 후보 중 하나를 골라 짧은 급증에 대해 다시 검사하고, 새 판정 근거를 보관합니다.

```sh
incident-to-promtool compare-candidates spike.test.yml --capture-summary spike.capture.json \
  --before baseline.rules.yml --from-passing training-passing.zip \
  --select-candidate 'for=1m, keep_firing_for=1m' \
  --json-report spike-review.json --export-passing spike-passing.zip --include-evidence
incident-to-promtool export-candidate spike-passing.zip --explain
```

`--select-candidate`를 생략하면 모든 후보를 보관 순서로 검사합니다. `--export-passing`은 이번 검사에서 통과한 후보만 새 ZIP에 저장합니다. 위 `spike-passing.zip`의 보고서는 급증 사례의 체크포인트 3개를 다루며, 앞선 두 장애의 측정값은 `training-passing.zip`에서 볼 수 있습니다.

#### 같은 룰이 여러 장애에서 통과한 근거 확인

룰을 채택하기 전, 보고서가 든 두 ZIP만으로 각 실행의 체크포인트와 타이밍 조건을 한 번에 읽을 수 있습니다. 위 예제의 두 ZIP이 있는 디렉터리에서 실행하세요.

```sh
incident-to-promtool export-candidate spike-passing.zip --explain --also-passed training-passing.zip
```

마지막 ZIP에 후보가 여럿이면 `--candidate 'NAME'`으로 고르세요. `--also-passed`를 반복하면 입력한 순서대로 앞선 실행을 표시하고 마지막에 기본 인수로 준 ZIP을 표시합니다. 모든 ZIP에서 같은 이름의 후보와 룰 파일의 내용·순서가 일치해야 합니다. 동일한 fixture 바이트가 여러 실행에 쓰였으면 보고서에 중복이 표시됩니다. fixture 해시가 없어 중복 여부를 판단할 수 없는 경우도 구분합니다. `--format json`에는 실행별 원본 비교 결과가 들어갑니다. [결제 큐 예제 보고서](demo/recovery/winner-review.md)

#### 시험한 기준 룰과 후보의 YAML 비교

`compare-candidates` 실행 시 `--export-passing FILE.zip --include-baseline`을 지정하면 그 실행의 기준 룰을 ZIP에 보관합니다. 보고서도 보관하려면 `--include-evidence`를 함께 쓰세요. 아래 명령은 `demo --holdout`의 최종 ZIP에서 기준 룰과 우승 후보의 SHA-256을 검증한 뒤 패치를 출력합니다. [실제 패치](demo/recovery/winner.patch)

```sh
incident-to-promtool export-candidate holdout-passing.zip --diff
```

현재 운영 설정과 비교하려면 `--against current.rules.yml`을 추가하세요. 이 방식은 이전 ZIP(v1·v2)에서도 동작합니다. 기본 입력은 네이티브 Prometheus 룰이며, 렌더링된 매니페스트에는 `--rule-format kubernetes`를 지정합니다. 파일이 여러 개면 평가 순서대로 `--against`를 반복하세요. 패치의 `rules-1.yml`, `rules-2.yml`은 각 순서의 네이티브 룰 파일에 대응합니다. 후보가 여러 개면 `--candidate 'NAME'`으로 선택하고, 비교한 내용이 같으면 빈 패치가 출력됩니다.

#### 패치 전후에 로컬 룰의 상태 확인

패치 직전에는 `--expect baseline`으로 현재 파일이 실제 검증에 사용한 기준 룰과 같은지 확인하세요. 적용한 뒤에는 같은 파일에 `--expect candidate`를 지정하면 통과한 후보의 바이트와 대조합니다. 기준 룰을 담은 ZIP(v3)과 로컬 파일만 필요합니다.

```sh
incident-to-promtool export-candidate holdout-passing.zip --check-current \
  --against current.rules.yml --expect baseline --format json
```

기댓값을 생략하면 기준 룰과 후보 중 어느 한쪽 전체와 일치할 때 통과합니다. 파일 여러 개 중 일부만 후보로 바뀌면 `partial`, 어느 쪽에도 없는 변경이 한 곳이라도 있으면 `drifted`입니다. 네이티브 파일에서는 주석만 달라져도 감지합니다. 종료 코드 `0`은 일치, `1`은 판정이 완료된 불일치, `2`는 입력 오류입니다. [GitHub Actions에서 적용 전후 검사하기](#check-the-rules-before-and-after-a-change)

### 알람 발화 타임라인

`timeline`은 생성한 `.test.yml`에 `--alertname`의 기대 동작이 들어 있는 테스트 그룹을 찾아, 같은 시계열에서 기존 룰과 수정 룰의 발화 시점을 비교합니다.

```sh
python3 incident_to_promtool.py timeline demo/generated/after.test.yml \
  --before demo/before.rules.yml --after demo/after.rules.yml \
  --alertname PaymentErrorsHigh --end 10m
```

`--start`(기본 `0s`)와 `--end`는 각 테스트 그룹 시작 기준의 오프셋이며, 양끝 모두 평가 간격에 맞춰 지정합니다. 보고 범위에는 시작과 끝이 모두 들어갑니다. 평가는 항상 `0s`에서 시작해 보고 범위 앞의 상태도 재현합니다. 룰 버전별로 워밍업과 선택한 모든 테스트 그룹을 합해 최대 10,000개의 평가 시점을 사용할 수 있습니다.

기본적으로 지정한 이름의 알람이 라벨 조합 하나에서라도 발화하면 해당 평가 시점을 발화로 기록합니다. 리포트에는 범위 안에서 처음 관측한 발화, 연속된 평가 시점에서 발화한 구간, 양쪽에서 모두 발화가 관측됐을 때의 첫 발화 차이(수정 − 기준)가 들어갑니다. 구간 끝은 마지막으로 발화가 관측된 시점입니다. `--end`까지 이어지는 구간의 해제 시각은 이후 관측이 있어야 판단할 수 있습니다.

결제 예제에서는 테스트 시작부터 기준 룰 `570s`, 수정 룰 `330s`에 처음 발화가 관측돼 수정 룰이 `240s` 앞섭니다. 기본 출력은 Markdown이며 `--format json`으로 JSON을 받습니다. 의존 룰은 `--before`와 `--after`를 반복해 지정하고, Kubernetes `PrometheusRule`은 `--rule-format kubernetes`를 사용합니다. `--promtool`로 실행 파일을 지정할 수 있습니다. 체크포인트에 정의한 기대 동작은 `compare`에서 검증합니다.

#### 리전별 발화 시점 검사

큐 임계값을 10에서 50으로 높여도 `QueueBacklog`는 서부 리전에서 1분에 발화합니다. 0분과 3분의 체크포인트도 모두 통과합니다. 동부 리전만 검사하면 최초 발화가 1분에서 3분으로 늦어져 1분 기한을 넘깁니다. 아래 데모는 이 상황을 재현하면 성공하고, 두 리전을 각각 검사하는 `compare`는 종료 코드 `1`을 반환합니다. [리전별 결과](demo/region/review.md) · [검사 정책](demo/region/timing.policy.json)

```sh
incident-to-promtool demo --region --output-dir region-demo
cd region-demo
incident-to-promtool compare queue.test.yml --before before.rules.yml --after after.rules.yml \
  --timeline-policy timing.policy.json
```

동부만 검사하려면 `timeline`에 `--match-label region=east`를 추가합니다. `compare`, `compare-candidates`, `compare-bundle`의 개별 시간 조건에는 `--timeline-match-label region=east`를 사용합니다. GitHub Action의 `timeline-match-labels`에는 한 줄에 한 쌍씩 적습니다. 여러 쌍을 지정하면 한 알람의 최종 라벨에 모든 값이 정확히 일치해야 합니다. UTF-8 라벨 이름을 사용할 수 있고, 값은 비워 둘 수 없습니다. `alertname`과 `__name__`은 예약된 이름입니다. 체크포인트에서는 모든 알람 인스턴스를 계속 검증합니다.

조건을 만족하는 인스턴스 중 하나라도 발화하면 해당 시점을 발화로 기록합니다. 동부의 서비스별 기한을 따로 확인하려면 각 검사에 `region`과 `service`를 함께 지정합니다. `promtool`의 JUnit 결과에서 라벨을 읽을 수 없으면 종료 코드 `2`로 중단합니다.

발화·해제 기한과 재발화 한도는 지정한 라벨의 발화를 기대하는 체크포인트가 있는 그룹을 검사합니다. 최대 지연은 해당 라벨로 기준 룰이 실제 발화한 그룹을 검사합니다. [동부의 타임라인 명령](#check-alert-timing-by-region)

#### CI에서 발화 지연 제한

`--max-delay`를 지정하면 `0s`부터 `--end`까지 관측한 최초 발화에 지연 게이트를 적용합니다. `--start`는 타임라인의 표시 범위를 정합니다. 기준 룰이 발화한 그룹마다 수정 룰도 `--end`까지 발화해야 하고, 최초 발화 차이(수정 − 기준)는 허용치 이하여야 합니다. 허용치와 같아도 통과합니다. `--max-delay 0s`는 기준과 같거나 더 이른 발화를 허용합니다.

기준 발화가 관측된 그룹만 지연을 검사합니다. 그런 그룹이 하나도 없으면 판정 근거가 부족해 게이트가 실패합니다.

```sh
python3 incident_to_promtool.py timeline demo/generated/after.test.yml \
  --before demo/after.rules.yml --after demo/before.rules.yml \
  --alertname PaymentErrorsHigh --start 9m --end 10m --max-delay 1m
```

`9m`부터 표시한 타임라인에서는 `30s` 차이가 보입니다. 게이트는 `0s`부터의 발화 지연 `240s`를 사용해 `1m` 한도를 초과한 것으로 판정합니다. Markdown에는 게이트 판정과 그 근거를 별도 표로 표시합니다.

`--max-delay`와 `--format json`을 같이 사용하면 JSON의 `gate`에 `mode`(`max-delay`), `max_delay_ms`, `passed`, `checked_groups`, `groups`가 들어갑니다. `groups`의 각 항목은 `group`, `status`, `before_first_firing_offset_ms`, `after_first_firing_offset_ms`, `first_firing_delta_ms`를 기록합니다. 이 시점과 차이는 `0s`부터 관측한 결과입니다. `status`는 `passed`, `delayed`, `missing_after`, `no_baseline` 중 하나입니다.

종료 코드는 게이트 없이 보고를 완료했거나 게이트를 통과했을 때 `0`, 게이트 실패 `1`, 입력 또는 실행 오류 `2`입니다.

`compare`, `compare-candidates`, `compare-bundle`에서 체크포인트와 타임라인을 함께 검사하려면 `--timeline-alertname`, `--timeline-end`와 함께 `--timeline-max-delay`, `--timeline-quiet-through`, `--timeline-fire-by`, `--timeline-resolve-by`, `--timeline-max-refires`, `--timeline-max-firing-instances`, `--timeline-max-distinct-instances` 중 필요한 조건을 지정합니다. 입력이 여러 개면 테스트 파일은 `--timeline-fixture`, 번들은 `--timeline-bundle`로 선택합니다. 여러 검사는 `--timeline-policy`로 구성할 수 있습니다. [발화 지연 정책](#발화-지연-정책)

#### 체크포인트 사이의 오탐 검사

`QueueBacklog`에서 `for: 2m`을 제거해도 0분과 4분에는 발화하지 않고 7분에는 발화해 체크포인트 3개를 모두 통과합니다. 하지만 수정 룰은 2분에 큐가 잠깐 밀렸을 때도 한 번 발화합니다. 5분부터 부하가 이어지면 수정 룰은 5분에 다시 발화하고 기준 룰은 7분에 처음 발화합니다. [오탐 검사 보고서](demo/quiet/review.md)

```sh
incident-to-promtool demo --quiet --output-dir quiet-demo
cd quiet-demo
incident-to-promtool timeline queue.test.yml --before before.rules.yml --after after.rules.yml \
  --alertname QueueBacklog --start 5m --end 8m --quiet-through 4m --fire-by 7m
```

데모는 오탐을 재현하면 종료 코드 `0`을 반환합니다. 위 `timeline` 명령은 5분부터 타임라인을 표시해도 0초부터 4분까지 양끝을 포함한 모든 평가 시점을 검사합니다. 2분에 발화한 기록이 있어 종료 코드는 `1`입니다. [체크포인트와 함께 검사하는 명령](#catch-a-false-alarm-between-checkpoints)

해당 경보의 체크포인트가 있는 모든 테스트 그룹을 검사합니다. 발화를 기대하는 체크포인트가 없어도 됩니다. 지정한 라벨에 맞는 수정 룰의 경보가 하나라도 발화하면 실패합니다. 대기 상태(`pending`)와 기준 룰의 발화는 판정에 영향을 주지 않습니다. JSON의 `quiet_gate.groups`에서 그룹별 최초 발화 시각과 발화한 평가 시점 수를 확인할 수 있습니다.

`timeline`은 룰이 없어도 무발화 검사를 통과할 수 있습니다. 룰이 남아 있는지도 확인하려면 [`compare`의 `--alert-coverage referenced`](#경보-이름-변경과-테스트-누락-검사)를 사용합니다. 이후 부하가 지속될 때 경보가 울리는지 확인하려면 발화를 기대하는 체크포인트와 `--fire-by`를 함께 지정합니다.

`--quiet-through`는 `--end` 이하여야 하며 `--fire-by`와 함께 쓸 때는 그 기한보다 일러야 합니다. 정책에는 `"quiet_through": "4m"`, GitHub Action에는 `timeline-quiet-through: '4m'`을 사용합니다.

평가 주기가 1분이면 `--quiet-through 1m --fire-by 90s`는 두 조건을 만족하는 평가 시점이 없어 종료 코드 `2`를 반환합니다. 해제 기한을 함께 설정한다면 발화 후 해제를 관측할 평가 시점도 하나 더 필요합니다.

이 예제에서 대기 시간 `for`를 1분과 2분으로 두면 오탐 없이 각각 6분과 7분에 발화합니다. 3분으로 두면 8분에 울려 기한을 넘깁니다. 포크에서 **Payment replay demo → Run workflow → quiet**를 선택하면 `payment-queue-quiet`에 네 후보의 비교 결과와 통과한 두 규칙을 담은 `passing-rules.zip`이 저장됩니다. [대기 시간별 결과](demo/quiet/holds.md)

데모의 `checkout-1m.patch`는 기준 룰의 `for: 2m` 한 줄만 `for: 1m`으로 바꿉니다. [패치 적용 예제](#catch-a-false-alarm-between-checkpoints)는 기준 룰의 복사본에 적용한 다음 검사를 통과한 규칙과 일치하는지 확인합니다.

#### 최초 발화 기한

`--fire-by`는 테스트 그룹 시작을 기준으로 수정 룰의 최초 발화 기한을 정합니다. 기한은 `--end` 이하여야 하며, 기한과 같은 시점에 발화해도 통과합니다. 게이트는 `0s`부터 `--end`까지 관측한 최초 발화를 사용합니다. `--start`는 표시 범위의 시작입니다.

선택한 알람이 체크포인트의 `exp_alerts`에 있는 그룹만 검사합니다. 라벨을 지정한 경우에는 그 라벨이 모두 일치해야 합니다. 발화를 기대하는 그룹이 하나도 없으면 입력 오류(`2`)입니다. 기준 룰의 발화 여부와 관계없이 수정 룰의 발화 시점으로 판정합니다.

```sh
python3 incident_to_promtool.py timeline demo/generated/after.test.yml \
  --before demo/before.rules.yml --after demo/before.rules.yml \
  --alertname PaymentErrorsHigh --end 10m --max-delay 0s --fire-by 7m
```

두 룰의 최초 발화 시점이 `570s`로 같으므로 상대 지연 검사는 통과합니다. 수정 룰은 `7m` 기한을 넘겨 기한 검사가 실패하며, 명령은 `1`로 종료합니다.

`--format json`에서 `gate`는 `--max-delay` 판정입니다. `--fire-by`를 지정하면 `deadline_gate`에 `mode`(`fire-by`), `fire_by_ms`, `passed`, `checked_groups`, `groups`를 추가합니다. 각 그룹에는 `after_first_firing_offset_ms`와 `passed`, `late`, `missing_after` 중 하나인 `status`가 들어갑니다. `--fire-by`를 지정한 리포트의 최상위 `passed`는 발화 조건 전체의 판정입니다.

#### 경보 해제 기한

결제 큐 예제는 0분에 정상, 2분에 발화, 6분에 정상인지를 검사합니다. 큐 깊이는 3분에 임계값 아래로 내려갑니다. 두 후보 모두 체크포인트와 2분 발화 기한을 지킵니다. 4분 해제 기한을 함께 검사하면 차이가 보입니다.

| 후보 룰 | 체크포인트 | 최초 발화 | 최종 해제 | 4분 해제 기한 |
| --- | ---: | ---: | ---: | --- |
| 기본 룰 | 3/3 | 2분 | 3분 | 통과 |
| `keep_firing_for: 2m` | 3/3 | 2분 | 5분 | 실패 |

설치한 CLI에서 `incident-to-promtool demo --recovery`를 실행하거나, 저장소 루트에서 `bash scripts/demo.sh --recovery`를 실행하세요. `--output-dir queue-replay`를 추가하면 새 디렉터리에 입력과 Markdown·JSON·JUnit 보고서가 저장됩니다. 데모는 표의 차이가 재현되면 성공합니다. 아래 비교 명령을 직접 실행하면 두 번째 후보가 해제 기한을 넘겨 종료 코드 `1`이 반환됩니다. [예제 시계열과 룰](demo/recovery)

```sh
python3 incident_to_promtool.py demo/recovery/incident.json \
  --matrix demo/recovery/incident.matrix.json --output queue.test.yml
python3 incident_to_promtool.py compare-candidates queue.test.yml \
  --before demo/recovery/baseline.rules.yml \
  --candidate immediate demo/recovery/baseline.rules.yml \
  --candidate held demo/recovery/keep-firing.rules.yml \
  --timeline-alertname PaymentQueueBacklog --timeline-end 6m \
  --timeline-fire-by 2m --timeline-resolve-by 4m
```

`timeline --resolve-by`는 발화를 기대하는 체크포인트가 있는 그룹마다 마지막 발화 다음의 조용한 평가 시점을 최종 해제로 기록합니다. 후보가 기한까지 해제되고 `--end`까지 다시 발화하지 않으면 통과합니다. 기한은 그룹 시작 기준이며 평가 사이에 둘 수 있습니다. 기한과 정확히 같은 시점에 해제돼도 통과합니다. 해제 후 재발화하면 마지막 발화를 기준으로 다시 계산합니다. `--start`로 표시 범위를 줄여도 판정에는 0부터의 기록을 사용합니다. 해제를 확인할 수 있도록 정상화 이후의 표본까지 캡처하세요.

JSON의 `resolution_gate.groups`에는 그룹별 기준 룰과 후보 룰의 마지막 발화 및 해제 시점이 밀리초로 들어갑니다. `status`는 기한 내 해제(`passed`), 기한 이후 해제(`late`), 마지막 평가에서 발화 중(`still_firing`), 발화 미관측(`missing_after`)을 구분합니다. 후자의 세 상태는 실패입니다. 발화를 기대하는 그룹이 하나도 없거나 기한이 `--end`를 넘으면 입력 오류(`2`)입니다.

#### 경보 재발화 횟수 제한

결제 큐 깊이가 3분에 한 번 임계값 아래로 내려갔다가 4분에 다시 올라옵니다. 7분부터는 임계값 아래에 머뭅니다. 아래 후보는 모두 체크포인트 세 개를 충족하고 2분에 처음 발화합니다. 재생 시작 후 9분까지 해제되고 중간에 다시 울리지 않아야 한다는 조건을 걸면 차이가 보입니다.

| `keep_firing_for` | 재발화 | 최종 해제 | 판정 |
| --- | --- | ---: | --- |
| 생략 | 5분에 1회 | 7분 | 재발화 한도 초과 |
| `2m` | 0회 | 9분 | 통과 |
| `4m` | 0회 | 11분 | 해제 기한 초과 |

설치한 CLI나 저장소의 `bash scripts/demo.sh --flapping`으로 재현할 수 있습니다. 아래 첫 명령은 이 결과를 재현하면 성공하고, 입력과 비교 보고서를 새 디렉터리에 저장합니다. 두 번째 명령은 `keep_firing_for`를 생략한 후보를 다시 검사합니다. 5분(`300s`)에 발생한 재발화를 보고하고 코드 `1`로 종료합니다.

```sh
incident-to-promtool demo --flapping --output-dir queue-dip
cd queue-dip
incident-to-promtool timeline queue.test.yml \
  --before keep-firing.rules.yml --after baseline.rules.yml \
  --alertname PaymentQueueBacklog --end 12m --fire-by 2m --resolve-by 9m --max-refires 0
```

`--max-refires N`은 경보가 처음 발화한 뒤, 한 번 이상의 평가 시점에서 조용해졌다가 다시 발화한 횟수를 셉니다. 지정한 경보 이름의 라벨 조합 중 하나라도 발화 중이면 같은 발화 구간이 이어집니다. Alertmanager의 알림 전송 주기는 별도로 설정됩니다. 각 그룹의 시작부터 `--end`까지 검사하므로 `--start`로 표를 잘라도 한도 판정은 같습니다.

발화를 기대하는 체크포인트가 있는 그룹마다 후보가 한 번 이상 발화하고 재발화가 `N`회 이하면 통과합니다. JSON의 `refire_gate.groups`에는 기준·후보의 재발화 횟수와 처음 한도를 넘은 평가 시점(`first_excess_refire_offset_ms`)이 담깁니다. 한 번도 발화하지 않으면 횟수는 `null`이고, 후보의 판정은 `missing_after`입니다. 정책 JSON에서는 정수로 `"max_refires": 0`, GitHub Action에서는 `timeline-max-refires: '0'`을 지정합니다.

#### 동시에 발화하는 경보 수 제한

큐 임계값을 100에서 10으로 낮춰도 `QueueBacklog`는 1분에 발화하고 5분에 해제되며 재발화하지 않습니다. 0분, 1분, 4분, 5분의 체크포인트도 모두 통과합니다. 그 사이에 경보가 울리는 파드 수는 **2분에 2개, 3분에 3개**까지 늘어납니다. [동시 발화 보고서](demo/fanout/review.md)

```sh
incident-to-promtool demo --fanout --output-dir fanout-demo
cd fanout-demo
incident-to-promtool compare queue.test.yml --before before.rules.yml --after after.rules.yml \
  --capture-summary capture.json --timeline-alertname QueueBacklog --timeline-end 5m \
  --timeline-fire-by 1m --timeline-resolve-by 5m --timeline-max-refires 0 \
  --timeline-max-firing-instances 1
```

데모는 이 상황을 재현하면 `0`으로 종료합니다. 위 비교는 2분에 처음으로 한도 1개를 넘어 `1`로 종료합니다. `--timeline-match-label pod=worker-1`을 추가하면 해당 파드만 집계하므로 다른 두 파드의 발화는 검출하지 못합니다.

이 예제에서 임계값을 **50**으로 바꾸면 `worker-1`에서만 경보가 울려 동시 발화 한도와 체크포인트 4개를 모두 통과합니다. 운영 환경의 임계값은 해당 큐의 장애 데이터로 검증하세요.

```sh
sed 's/queue > 10$/queue > 50/' after.rules.yml > fixed.rules.yml
incident-to-promtool compare queue.test.yml --before after.rules.yml --after fixed.rules.yml \
  --capture-summary capture.json --timeline-alertname QueueBacklog --timeline-end 5m \
  --timeline-fire-by 1m --timeline-resolve-by 5m --timeline-max-refires 0 \
  --timeline-max-firing-instances 1
```

포크에서 **Payment replay demo → Run workflow → fanout**을 실행하면 `review.md`와 `fixed.md`를 함께 받을 수 있습니다.

`timeline`에서는 `--max-firing-instances 1`, [정책](#발화-지연-정책)에서는 `"max_firing_instances": 1`, GitHub Action에서는 `timeline-max-firing-instances: '1'`을 사용합니다. 발화를 기대하는 체크포인트가 없어도 해당 경보의 체크포인트가 있는 그룹마다 `0s`부터 `--end`까지 검사합니다. `--start`로 표시 범위를 줄여도 검사 범위는 같습니다.

각 평가 시점에 지정한 라벨 조건을 만족하며 발화 중인 경보의 최종 라벨 조합을 중복 없이 셉니다. Alertmanager는 여러 경보를 하나의 알림으로 묶을 수 있습니다. 수정 룰의 동시 발화 수가 한도 이하면 통과합니다. 한도는 0 이상의 정수로, `0`은 전체 구간에서 발화를 금지하므로 발화·해제 기한, 최대 지연, 재발화 한도와 함께 사용할 수 없습니다.

`review.json`의 `timeline.instance_gate.groups`에서 그룹별 기준·수정 룰의 최대 동시 발화 수(`before_peak`, `after_peak`)와 그 수에 처음 도달한 시각(`before_peak_offset_ms`, `after_peak_offset_ms`)을 확인할 수 있습니다. 한도를 넘으면 `status`가 `too_many_instances`이고 최초 초과 시각(`first_excess_offset_ms`), 당시 발화 수(`first_excess_count`), 초과한 평가 시점 수(`excess_ticks`)가 기록됩니다.

#### 장애 전체의 고유 경보 인스턴스 수 제한

![2분에는 누적 2개, 3분에는 누적 3개가 발화했습니다. 4분에 원래 파드가 다시 선택돼도 누적 개수는 그대로입니다.](demo/churn/timeline.svg)

서비스마다 최근 2분간 평균 큐 깊이가 가장 큰 파드를 `topk`로 선택하면 1분부터 4분까지 `worker-1`에서만 경보가 울립니다. 최신 값으로 비교하면 매분 `worker-1 → worker-2 → worker-3 → worker-1` 순서로 대상이 바뀝니다. 두 룰 모두 체크포인트 4개와 동시 발화 한도 1개를 통과하지만, 장애 전체에서 경보가 울린 파드는 **1개에서 3개**로 늘어납니다. [고유 인스턴스 검사 보고서](demo/churn/review.md)

```sh
incident-to-promtool demo --churn --output-dir churn-demo
cd churn-demo
incident-to-promtool compare queue.test.yml --before before.rules.yml --after after.rules.yml \
  --capture-summary capture.json --timeline-alertname QueueBacklog --timeline-end 5m \
  --timeline-fire-by 1m --timeline-resolve-by 5m --timeline-max-refires 0 \
  --timeline-max-firing-instances 1 --timeline-max-distinct-instances 1
```

데모는 이 상황을 재현하면 `0`으로 종료합니다. 위 비교는 2분에 `worker-2`에서 두 번째 고유 인스턴스가 발화해 `1`로 종료합니다. `--before after.rules.yml --after before.rules.yml`로 순서를 바꿔 평균을 쓰던 룰로 복원하면 두 한도를 모두 통과합니다. 포크에서 **Payment replay demo → Run workflow → churn**을 실행하면 `review.md`와 `restored.md`를 함께 받을 수 있습니다.

`timeline`에서는 `--max-distinct-instances 1`, [정책](#발화-지연-정책)에서는 `"max_distinct_instances": 1`, GitHub Action에서는 `timeline-max-distinct-instances: '1'`을 사용합니다. 해당 경보의 체크포인트가 있는 그룹마다 `0s`부터 `--end`까지 검사합니다. 발화를 기대하는 체크포인트가 없어도 되며 `--start`로 표시 범위를 줄여도 검사 구간은 같습니다.

조건에 맞는 최종 라벨 조합이 같으면 잠시 해제됐다 다시 발화하거나 주석이 바뀌어도 한 번만 셉니다. Alertmanager의 알림 수는 그룹화 설정에 따라 달라집니다.

`review.json`의 `timeline.distinct_instance_gate.groups`에는 고유 인스턴스 수(`before_distinct`, `after_distinct`)와 값이나 존재 여부가 달라지는 라벨 키(`before_varying_labels`, `after_varying_labels`)가 기록됩니다. 이 예제에서 수정 룰의 인스턴스를 구분하는 키는 `pod`입니다. 한도를 넘으면 `status`가 `too_many_distinct_instances`이고 최초 초과 시각(`first_excess_offset_ms`)과 그때까지의 고유 인스턴스 수(`first_excess_count`)가 기록됩니다.

#### Git 커밋의 룰로 타임라인 재생

`timeline`에서도 `--before-ref`와 `--after-ref`를 지정해 각 커밋의 룰을 읽을 수 있습니다. 두 커밋의 공통 경로를 `--rule-file`로 제공하거나, `--before-rule-file`과 `--after-rule-file`로 양쪽 목록을 각각 제공합니다. 룰 경로는 저장소 루트 기준이며 각 옵션을 반복할 수 있습니다. `--repo DIR`을 생략하면 현재 디렉터리의 Git 저장소를 사용합니다.

`--fixture-ref`를 지정하면 그 커밋에서 테스트 파일과 선택한 `--capture-summary` 파일 한 개를 읽습니다. 두 경로는 저장소 루트 기준입니다. `--fixture-ref`를 생략하면 현재 디렉터리 기준의 로컬 경로나 절대 경로를 사용합니다. 캡처 요약을 제공하면 테스트 파일의 SHA-256을 검증합니다.

```sh
python3 incident_to_promtool.py timeline tests/fixtures/payment.test.yml \
  --before-ref 'HEAD^1' --after-ref HEAD --rule-file prometheus/payment.rules.yml \
  --fixture-ref 'HEAD^1' --capture-summary tests/fixtures/payment.capture.json \
  --alertname PaymentErrorsHigh --end 10m --max-delay 1m --format json
```

룰을 읽는 두 Git ref와 선택한 테스트 ref를 로컬에 가져와야 합니다. GitHub Actions에서는 `fetch-depth: 0`으로 필요한 이력을 가져올 수 있습니다. PR의 두 커밋을 직접 비교하려면 `github.event.pull_request.base.sha`와 `github.event.pull_request.head.sha`를 기준 및 수정 ref로 사용합니다.

Git 리포트는 확정된 커밋 ID와 사용한 룰 경로를 기록합니다. JSON에서는 `commits`와 `rule_files`로 확인할 수 있습니다. `--fixture-ref`는 `fixture_commit`을, `--capture-summary`는 검증한 요약의 경로 `capture_summary`를 추가합니다. 둘 중 하나를 지정하면 테스트의 해시 `fixture_sha256`도 포함합니다.

### JSON 리포트

자동화에서 비교 결과를 읽으려면 `--json-report`를 추가합니다. JSON 출력은 새 경로를 지정합니다. 종료 코드 `0`과 `1`에서 JSON이 기록되고, 입력이나 실행 오류(`2`)가 발생하면 JSON 파일은 생성되지 않습니다.

```sh
python3 incident_to_promtool.py compare demo/generated/after.test.yml \
  --before demo/before.rules.yml --after demo/after.rules.yml \
  --json-report demo/generated/review.json > demo/generated/review.md
```

- `schema_version`은 `1`입니다. `gate`에는 체크포인트 검사 모드 `mode`와 통과 여부 `passed`가 들어갑니다.
- `--alert-coverage`를 지정하면 `alert_coverage`에 모드 `mode`, 통과 여부 `passed`, 경보 이름별 결과 `checks`가 기록됩니다. 각 이름의 후보 룰 수, 체크포인트 수, 발화를 기대하는 체크포인트 수를 확인할 수 있습니다.
- `commits`는 Git 비교의 `{before, after}` 커밋 ID이며 파일 경로로 비교할 때는 `null`입니다.
- `summary`에는 `before`와 `after`의 `{matched, total}` 및 `newly_failed`, `fixed`, `still_failing` 건수가 들어갑니다.
- `fixtures`는 `path`, `before`, `after`, `changes`를 담은 배열입니다. 각 `changes` 항목은 `group`(1부터 시작), `alertname`, `offset_ms`(테스트 시작 기준), `change`, `before_diagnostic`, `after_diagnostic`를 포함합니다. `change`는 `newly_failed`, `fixed`, `still_failing` 중 하나이며, 해당 버전에서 조건을 충족한 경우 진단값은 `null`입니다.
- `--fixture-ref`를 지정하면 최상위 `fixture_commit`에 테스트 파일을 읽은 커밋 ID를 기록합니다. 각 `fixtures` 항목은 커밋에서 읽었거나 캡처 요약으로 검증했을 때 `sha256`을 포함합니다. 캡처 요약으로 검증한 경우 `capture_summary`에 요약 경로를 기록합니다.
- `--before-rule-file`과 `--after-rule-file`을 사용하면 최상위 `rule_files`의 `before`와 `after` 배열에 기준 커밋과 수정 커밋의 룰 경로 목록을 기록합니다.

### JUnit XML 리포트

`compare`와 `compare-bundle`에서 `--junit-report PATH`로 JUnit XML을 저장합니다. 출력에는 새 경로를 지정합니다. `--json-report`를 함께 사용할 때는 두 리포트에 서로 다른 경로를 사용합니다. 리포트는 비교가 완료되는 종료 코드 `0`과 `1`에서만 생성됩니다.

```sh
python3 incident_to_promtool.py compare demo/generated/after.test.yml \
  --before demo/before.rules.yml --after demo/after.rules.yml \
  --json-report demo/generated/payment-review.json \
  --junit-report demo/generated/payment-review.xml
```

테스트 파일마다 스위트 하나, 검사 시점마다 테스트 케이스 하나를 기록합니다. `strict`에서는 수정 룰의 모든 불일치가 실패이고, `regressions`에서는 새로 발생한 불일치가 실패입니다. 다시 통과한 검사와 `regressions`에서 허용한 기존 실패의 진단은 `system-out`에 기록합니다.

`--alert-coverage`를 지정하면 `Alert rule coverage` 스위트에 검사 대상 경보 이름별로 테스트 케이스 하나가 추가됩니다.

### Git 커밋으로 비교

두 Git ref를 지정하면 현재 체크아웃을 유지한 채 각 커밋에서 룰을 읽습니다. Markdown 리포트에는 확정된 두 커밋 ID가 들어가며 종료 코드는 파일 경로로 비교할 때와 같습니다.

```sh
python3 incident_to_promtool.py compare \
  tests/fixtures/payment.test.yml tests/fixtures/checkout.test.yml \
  --before-ref "$BASE_SHA" --after-ref "$HEAD_SHA" \
  --rule-file prometheus/payment.rules.yml \
  --rule-file prometheus/checkout.rules.yml > review.md
```

`--repo`를 생략하면 현재 디렉터리의 Git 저장소를 사용합니다. `--rule-file`에는 두 커밋에 모두 있는 일반 파일의 경로를 저장소 루트 기준으로 지정합니다. 경로 구분자는 `/`입니다. 의존 룰 파일은 `--rule-file`을 반복해서 추가하세요. `--promtool`로 실행 파일을 지정할 수 있습니다.

PR의 기준 커밋에 있는 기대 동작으로 비교하려면 `--fixture-ref 'HEAD^1'`을 추가할 수 있습니다. 이 경우 작업 트리에서 파일을 수정했거나 그 경로에 파일이 없어도 지정한 커밋에서 테스트 파일과 선택한 캡처 요약을 읽습니다. 두 파일의 경로는 모두 저장소 루트 기준입니다.

```sh
python3 incident_to_promtool.py compare tests/fixtures/payment.test.yml \
  --before-ref 'HEAD^1' --after-ref HEAD --rule-file prometheus/payment.rules.yml \
  --fixture-ref 'HEAD^1' --capture-summary tests/fixtures/payment.capture.json
```

룰 파일의 이름을 바꾸거나 여러 파일을 분할·병합하는 경우에는 `--before-rule-file`과 `--after-rule-file`로 각 커밋의 경로를 지정합니다. `--before-ref`와 `--after-ref` 및 양쪽 경로 목록을 모두 제공하며, 경로는 저장소 루트 기준입니다. 공통 경로(`--rule-file`), 커밋별 경로, 로컬 파일(`--before`, `--after`) 중 한 방식을 선택합니다. `--rule-format kubernetes`는 두 커밋의 룰에 적용합니다.

```sh
python3 incident_to_promtool.py compare tests/fixtures/payment.test.yml \
  --before-ref 'HEAD^1' --after-ref HEAD --fixture-ref 'HEAD^1' \
  --before-rule-file prometheus/payment.rules.yml \
  --after-rule-file prometheus/payment/alerts.yml \
  --after-rule-file prometheus/payment/recording.yml \
  --json-report review-split.json
```

### GitHub Actions에서 PR 검사

테스트 파일과 룰을 커밋한 뒤 PR 워크플로에 액션을 추가합니다. 기본 PR 체크아웃에서 읽은 동일한 테스트 파일을 적용해 GitHub가 만든 머지 후보(`HEAD`)와 그 첫 부모(`HEAD^1`)를 비교합니다. 두 커밋이 로컬 Git 이력에 있도록 전체 이력을 가져옵니다.

```yaml
name: Alert rule review
on:
  pull_request:
permissions:
  contents: read
jobs:
  compare:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v6
        with:
          fetch-depth: 0
          persist-credentials: false
      - name: Compare alert rules
        id: compare
        uses: cynkai/incident-to-promtool@v0.25.0
        with:
          fixtures: |
            tests/fixtures/payment.test.yml
            tests/fixtures/checkout.test.yml
          rule-files: |
            prometheus/payment.rules.yml
            prometheus/checkout.rules.yml
```

테스트 파일을 하나 검사하면 `fixture`, 여러 개 검사하면 `fixtures`를 사용합니다. 테스트 파일은 `repo-path` 기준 경로이며 `fixtures`에서는 한 줄에 하나씩 적습니다. 두 커밋의 룰 경로가 같으면 `rule-files`에 저장소 루트 기준으로 한 줄에 하나씩 적습니다.

파일 이동이나 분할·병합을 비교할 때는 `fixture` 또는 `fixtures`와 함께 `before-rule-files`와 `after-rule-files`를 모두 지정합니다. 공통 `rule-files`와 커밋별 목록 중 한 방식을 선택합니다. 각 목록에는 저장소 루트 기준 경로를 한 줄에 하나씩 적습니다. 위 비교 단계의 `with`를 아래와 같이 바꿀 수 있습니다.

```yaml
with:
  fixture: tests/fixtures/payment.test.yml
  fixture-ref: 'HEAD^1'
  before-rule-files: |
    prometheus/payment.rules.yml
  after-rule-files: |
    prometheus/payment/alerts.yml
    prometheus/payment/recording.yml
```

| 선택 입력 | 기본값과 용도 |
| --- | --- |
| `repo-path` | `.`. 체크아웃한 Git 저장소 경로 |
| `rule-format` | `prometheus`. 렌더링된 `PrometheusRule`은 `kubernetes`. 번들에 담긴 기준 룰을 사용할 때는 수정 룰에만 적용합니다. |
| `before-ref`, `after-ref` | `HEAD^1`, `HEAD`. 다른 Git ref를 쓰려면 두 커밋을 미리 가져옵니다. |
| `fixture-ref` | `fixture` 또는 `fixtures`에서 사용합니다. 기본은 작업 트리이며, PR 기준 커밋의 테스트를 쓰려면 `with`에 `fixture-ref: 'HEAD^1'`을 지정합니다. |
| `capture-summaries` | `fixture` 또는 `fixtures`에서 사용합니다. v1 캡처 요약 경로를 테스트 파일과 같은 순서로 한 줄에 하나씩 지정합니다. `fixture-ref`를 쓰면 같은 커밋의 저장소 루트 기준 경로를 사용합니다. |
| `archive-working-inputs` | 기본값 `'false'`. `fixture-ref`를 생략한 작업 트리 비교에서 `'true'`로 설정하면 원본 입력 ZIP 경로를 `fixture-inputs-archive-path`로 제공합니다. |
| `gate` | `strict`. 체크포인트 중 새로 실패한 항목만 판정에 반영하려면 `gate: regressions`를 지정합니다. |
| `alert-coverage` | 기본값은 꺼짐입니다. [경보 이름 검사](#경보-이름-변경과-테스트-누락-검사)를 켜려면 `referenced`, `all`, `positive` 중 하나를 지정합니다. |
| `annotations` | 기본값 `'true'`. GitHub Checks에 표시하는 오류 주석을 끄려면 `'false'`로 지정합니다. |
| `promtool-path` | 생략하면 Linux x64에서 고정된 Promtool 3.11.0을 설치합니다. 기존 실행 파일은 작업 디렉터리 기준 경로나 `PATH`에 있는 명령으로 지정합니다. |

`kubernetes` 모드나 `alert-coverage`를 사용하면 액션이 PyYAML 6.0.3을 격리된 가상 환경에 설치합니다. `alert-coverage`를 지정하면 `steps.compare.outputs.alert-coverage-passed`에 문자열 `true` 또는 `false`로 결과를 제공합니다.

완료된 비교는 실행 요약을 남기며 `steps.compare.outputs.report-path`로 Markdown 경로, `steps.compare.outputs.json-report-path`로 JSON 경로, `steps.compare.outputs.junit-report-path`로 JUnit XML 경로, `steps.compare.outputs.newly-failed`로 새로 실패한 체크포인트 수(문자열)를 제공합니다. 게이트를 통과하지 못해도 이 출력들은 제공됩니다. 입력이나 실행 오류는 단계 로그에만 표시됩니다.

비교 리포트가 단계 요약의 남은 공간을 넘으면 변경 전후의 체크포인트 일치 건수와 실행한 게이트의 판정을 요약합니다. 자세한 진단은 `report-path`의 전체 Markdown에서 확인할 수 있습니다.

GitHub Checks의 오류 주석은 어떤 장애로 실패를 재현했는지 보여줍니다. 예를 들어 결제 경보가 다시 울리지 않으면 해당 테스트 파일이나 ZIP의 주석에 `PaymentErrorsHigh`, 테스트 그룹, 검사 시점과 promtool의 기대값·관측값이 표시됩니다. 발화 시간 검사는 허용 시간과 관측 결과를, 표본 검사는 공백 구간이나 누락된 메트릭을 표시합니다. 경보 이름 검사는 누락된 룰이나 체크포인트를 표시합니다. 한 단계에 최대 10개를 표시하며, 여러 종류의 검사가 실패하면 각 종류의 실패를 먼저 하나씩 보여줍니다. `gate: regressions`에서는 체크포인트 중 새로 실패한 항목에만 주석을 달며, 다른 검사의 실패는 계속 표시합니다.

게이트가 실패한 경우에도 후속 단계에서 JSON을 읽으려면 해당 단계에 `if: ${{ always() && steps.compare.outputs.json-report-path != '' }}`를 지정합니다. JUnit XML에는 같은 조건에서 `junit-report-path`를 사용합니다.

#### CI 결과를 로컬에서 재현

실패한 비교의 실행 요약과 Markdown 보고서에는 **Reproduce locally**가 표시됩니다. 명령에는 CI에서 실제로 읽은 기준·수정 커밋 SHA, 검사한 장애 목록, 룰과 정책 옵션이 들어갑니다. 규칙 저장소의 로컬 복제본에 해당 커밋이 있어야 합니다. PR의 머지 커밋으로 검사했다면 그 커밋이 포함된 Git ref도 가져옵니다. 로컬에는 CI와 같은 버전의 CLI와 `promtool`을 준비합니다. 액션이 기본 설치하는 `promtool`은 3.11.0입니다. [CLI 설치](#install-the-cli-from-github)

비교가 완료되면 성공·실패 모두 `replay-script-path` 출력으로 같은 검사를 실행할 POSIX 셸 스크립트가 제공됩니다. 위 비교 단계 다음에 아래 단계를 추가하면 GitHub Actions 실행 화면에서 스크립트와 보고서를 내려받을 수 있습니다. 마지막 줄은 아래에서 설명하는 입력 보관 옵션을 켰을 때 생성되는 ZIP 경로입니다.

```yaml
- name: Save incident replay
  if: ${{ always() && steps.compare.outputs.replay-script-path != '' }}
  uses: actions/upload-artifact@v4
  with:
    name: incident-replay
    path: |
      ${{ steps.compare.outputs.replay-script-path }}
      ${{ steps.compare.outputs.json-report-path }}
      ${{ steps.compare.outputs.fixture-inputs-archive-path }}
```

아티팩트를 풀고 규칙 저장소에서 아래 명령을 실행합니다. `bundle`과 `fixture-ref`로 지정한 파일은 스크립트에 기록된 커밋에서 읽습니다. 작업 트리 입력은 함께 보관한 `working-inputs.zip`에서 읽습니다. 입력 보관 옵션을 생략한 경우에는 CI에서 사용한 파일들을 같은 경로에 준비하고 같은 저장소 하위 디렉터리에서 실행합니다.

```sh
sh /path/to/replay.sh
```

로컬 JSON과 JUnit도 저장하려면 `sh /path/to/replay.sh --json-report local.json --junit-report local.xml`처럼 새 출력 경로를 넘깁니다. `promtool` 실행 파일을 직접 지정하려면 `--promtool /path/to/promtool`을 사용합니다.

CLI에서 같은 검사를 구성하려면 작업 트리의 `compare` 명령에 `--fixture-inputs-sha256=record --json-report review.json`을 추가합니다. 이후 실행에 `--fixture-inputs-sha256=<해시>`를 주면 JSON의 `fixture_inputs_sha256`과 같은 입력인지 검사합니다. 해시는 입력 순서와 파일 바이트를 반영하므로 공백만 바뀐 파일도 구분합니다. Git에 고정된 fixture에는 `--fixture-ref`를 사용합니다.

##### CI에서 생성한 입력까지 보관하기

예를 들어 PR 워크플로가 `generated/payment.test.yml`을 만들었다면, 비교 단계의 `with`를 다음처럼 설정합니다. 위의 아티팩트 업로드 단계가 스크립트와 ZIP을 함께 보관합니다.

```yaml
with:
  fixture: generated/payment.test.yml
  capture-summaries: generated/payment.capture.json
  rule-files: prometheus/payment.rules.yml
  archive-working-inputs: 'true'
```

다운로드한 `replay.sh`와 `working-inputs.zip`을 같은 디렉터리에 두고 규칙 저장소에서 스크립트를 실행합니다. 스크립트는 ZIP 안의 테스트, 지정한 캡처 요약과 타이밍 정책을 읽어 CI에서 기록한 SHA-256을 확인합니다. 로컬에 `generated/` 디렉터리가 없어도 되고, 같은 이름으로 작업 중인 파일이 있어도 그대로 보존됩니다. Windows에서 Linux CI의 경로를 그대로 재현하려면 WSL의 CLI와 `promtool`을 사용합니다. ZIP에는 실제 시계열 값과 라벨이 들어가므로, 업로드할 때는 해당 장애 데이터를 공유할 수 있는 워크플로에서 사용합니다.

CLI에서 파일별 해시가 있는 `review.json`과 원본 입력을 가지고 있다면 다음처럼 새 ZIP을 만들 수 있습니다. `--base-dir DIR`로 보고서에 기록된 상대 경로의 기준을 지정할 수 있습니다. 기록 이후 파일이 달라지거나 누락되면 명령은 종료 코드 `2`를 반환합니다.

```sh
incident-to-promtool pack-inputs review.json --output working-inputs.zip
```

직접 비교하려면 원래의 `compare` 명령에 `--fixture-inputs-archive /path/to/working-inputs.zip`을 추가합니다. 테스트·캡처 요약·정책의 인자에는 기록 당시의 경로와 순서를 사용합니다. 특정 실행의 보고서와도 대조하려면 `--fixture-inputs-manifest /path/to/review.json`을 함께 지정합니다.

##### 복원해야 할 입력 파일 찾기

작업 트리를 사용한 새 비교 보고서는 `fixture_inputs`에 테스트 파일, 캡처 요약, 타이밍 정책의 역할·경로·SHA-256을 기록합니다. 내려받은 `review.json`으로 로컬 파일만 점검하려면 아래 명령을 실행합니다. Git과 promtool 없이도 실행할 수 있습니다.

```sh
incident-to-promtool verify-inputs /path/to/review.json
```

상대 입력 경로의 기준은 명령을 실행한 디렉터리입니다. 다른 곳에서 실행할 때는 `--base-dir ./checkout/oncall`처럼 CI가 사용했던 작업 디렉터리를 지정합니다. 모두 일치하면 검사 건수와 전체 해시를 표시하고 `0`으로 종료합니다. 누락·변경·읽기 오류가 있으면 종료 코드는 `2`이며, 복원할 파일을 역할과 경로로 최대 10개까지 표시하고 나머지 건수를 알려줍니다.

예를 들어 `payment.test.yml`에 빈 줄이 추가되고 `summary.json`이 빠졌다면 같은 실행에 `changed fixture #1 'payment.test.yml'`와 `missing capture summary #1 'summary.json'`이 함께 표시됩니다.

CI가 생성한 `replay.sh`와 복사 가능한 재실행 명령에도 파일별 해시가 들어갑니다. 직접 `compare`를 호출할 때는 `--fixture-inputs-manifest /path/to/review.json`을 더하면 같은 진단을 받습니다. 해시 검사는 명령에 지정한 입력의 역할·순서·바이트를 대조하므로 다른 디렉터리에서도 사용할 수 있습니다. 타이밍 정책에 `source`를 지정했다면 그 경로와 명령의 테스트 경로가 일치해야 합니다. 전체 해시만 들어 있는 이전 보고서는 기존 `--fixture-inputs-sha256=<해시>`로 검사할 수 있습니다.

#### PR에서 최초 발화 지연 검사

`timeline-alertname`, `timeline-end`와 함께 최초 발화 지연(`timeline-max-delay`), 오탐 검사(`timeline-quiet-through`), 발화 기한(`timeline-fire-by`), 해제 기한(`timeline-resolve-by`), 재발화 한도(`timeline-max-refires`), [동시 발화 한도](#동시에-발화하는-경보-수-제한)(`timeline-max-firing-instances`), [고유 인스턴스 한도](#장애-전체의-고유-경보-인스턴스-수-제한)(`timeline-max-distinct-instances`) 중 하나 이상을 설정합니다. `fixture` 또는 `fixtures`에서는 `timeline-fixture`, `bundle` 또는 `bundles`에서는 `timeline-bundle`로 대상을 선택합니다. 입력이 하나면 그 파일을 기본으로 선택합니다. 여러 개면 해당 선택 옵션이 필요합니다. 선택할 때는 입력에 적은 경로를 그대로 사용합니다.

체크포인트 검사에서 읽은 테스트와 룰을 사용해 `0s`부터 `timeline-end`까지 발화 상태를 관측합니다. `timeline-end`는 선택한 테스트의 평가 간격에 맞춥니다. 선택한 체크포인트 게이트(`strict` 또는 `regressions`)와 지정한 타임라인 조건을 모두 통과하면 단계가 성공합니다.

```yaml
with:
  fixture: tests/fixtures/payment.test.yml
  fixture-ref: 'HEAD^1'
  capture-summaries: |
    tests/fixtures/payment.capture.json
  rule-files: |
    prometheus/payment.rules.yml
  timeline-alertname: PaymentErrorsHigh
  timeline-end: '10m'
  timeline-max-delay: '0s'
  timeline-fire-by: '7m'
```

Markdown은 체크포인트 결과와 발화 타임라인을 함께 보여줍니다. JSON의 `timeline`에는 발화 타임라인과 지정한 발화 조건의 판정을 담고, 최상위 `gate`는 체크포인트 판정을 담습니다. JUnit XML에는 `Alert firing delay` 스위트가 추가되며 타임라인 검사 하나당 테스트 케이스 하나가 전체 검사 수에 반영됩니다.

발화 검사를 켜면 `steps.compare.outputs.timeline-passed`에 발화 조건 전체의 통과 여부를 문자열 `true` 또는 `false`로 제공합니다. 게이트가 실패해도 이 값을 읽을 수 있습니다. `newly-failed`는 새로 실패한 체크포인트 수입니다.

#### 발화 지연 정책

여러 알람이나 장애를 함께 검사할 때는 CLI의 `compare`, `compare-candidates`, `compare-bundle`에 `--timeline-policy PATH`를 지정합니다. GitHub Action 입력은 `timeline-policy`입니다. 정책 방식과 위의 개별 시간 조건 옵션 중 하나를 선택합니다.

아래 `tests/fixtures/payment-timing.json`은 두 결제 장애의 테스트 파일에서 같은 `PaymentErrorsHigh` 알람을 검사합니다.

```json
{
  "schema_version": 1,
  "checks": [
    {"source": "tests/fixtures/payment-timeout.test.yml", "alertname": "PaymentErrorsHigh", "end": "10m", "max_delay": "0s", "fire_by": "7m"},
    {"source": "tests/fixtures/payment-peak.test.yml", "alertname": "PaymentErrorsHigh", "end": "10m", "fire_by": "7m", "max_refires": 0, "max_firing_instances": 1, "max_distinct_instances": 3}
  ]
}
```

입력이 하나면 `source`를 생략할 수 있습니다. 여러 개면 각 검사에 명령이나 액션에 지정한 테스트 또는 ZIP 경로를 그대로 적습니다. 같은 `source`와 `alertname`도 `match_labels`가 다르면 여러 번 검사할 수 있습니다. 예를 들어 `"match_labels": {"region": "east"}`로 동부를 지정합니다. 각 검사에는 `max_delay`, `quiet_through`, `fire_by`, `resolve_by`, `max_refires`, `max_firing_instances`, `max_distinct_instances` 중 하나 이상을 지정합니다.

`max_refires`, `max_firing_instances`, `max_distinct_instances`에는 0 이상의 정수를 사용합니다. [동시 발화 한도](#동시에-발화하는-경보-수-제한)나 [고유 인스턴스 한도](#장애-전체의-고유-경보-인스턴스-수-제한)가 0이면 `fire_by`, `resolve_by`, `max_delay`, `max_refires`와 함께 지정할 수 없습니다.

`end`는 해당 테스트의 평가 시점에 맞추고 발화·해제 기한은 `end` 이하로 지정합니다. [오탐 검사](#체크포인트-사이의-오탐-검사)의 `quiet_through`는 `end` 이하여야 하며 `fire_by`와 함께 사용하면 `fire_by`보다 빨라야 합니다. `max_delay`에는 `0s`도 사용할 수 있습니다. 전체 정책은 룰 버전마다 최대 10,000개의 평가 시점을 사용할 수 있습니다.

`compare`에서 `--fixture-ref`를 사용하면 그 커밋에서 정책을 읽습니다. Git의 `compare-bundle`은 `--bundle-ref`에서, Action의 번들 비교는 `before-ref`에서 정책을 읽습니다. 이때 정책과 `source` 경로는 저장소 루트 기준입니다. 나머지 경우에는 로컬 파일 경로를 사용합니다.

두 테스트 파일과 정책을 기준 커밋에 보관한 뒤 실행합니다.

```sh
python3 incident_to_promtool.py compare \
  tests/fixtures/payment-timeout.test.yml tests/fixtures/payment-peak.test.yml \
  --before-ref 'HEAD^1' --after-ref HEAD --rule-file prometheus/payment.rules.yml \
  --fixture-ref 'HEAD^1' --timeline-policy tests/fixtures/payment-timing.json \
  --json-report review-policy.json
```

위 PR 워크플로의 비교 단계에도 같은 경로를 지정할 수 있습니다.

```yaml
- name: Compare alert rules and timing policy
  id: compare
  uses: cynkai/incident-to-promtool@v0.25.0
  with:
    fixtures: |
      tests/fixtures/payment-timeout.test.yml
      tests/fixtures/payment-peak.test.yml
    fixture-ref: 'HEAD^1'
    rule-files: |
      prometheus/payment.rules.yml
    timeline-policy: tests/fixtures/payment-timing.json
```

JSON의 `timeline_policy`에는 정책 경로 `path`, 읽은 파일 바이트의 `sha256`, 커밋에서 읽었을 때의 `commit`, 정책 전체 판정 `passed`, 검사별 타임라인 `checks`가 들어갑니다. 각 검사 결과는 단일 `timeline`과 같은 구조를 사용합니다. `timeline-passed`는 모든 정책 검사의 통과 여부입니다. JUnit의 `Alert firing delay` 스위트에는 정책 검사마다 테스트 케이스 하나가 들어갑니다. 단계가 성공하려면 체크포인트 검사와 정책 검사가 모두 통과해야 합니다.

#### PR에서 새 번들 검증

아래 `verify-bundle` 액션은 PR 커밋의 `incidents/` 아래에서 장애 재현 ZIP을 찾아 각 파일의 해시와 최대 표본 간격 `45s`를 검사합니다. 새 ZIP을 커밋하면 같은 검사가 자동으로 적용되며 결과는 GitHub Actions 실행 요약에 표시됩니다.

```yaml
name: Verify incident bundles
on: pull_request
permissions:
  contents: read
jobs:
  verify:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v6
      - id: verify
        uses: cynkai/incident-to-promtool/verify-bundle@v0.25.0
        with:
          bundle-dir: incidents
          bundle-max-gap: '45s'
          summary-max-bundles: 10
      - uses: actions/upload-artifact@v4
        if: ${{ always() && steps.verify.outputs.json-report-path != '' }}
        with:
          name: bundle-verification
          path: |
            ${{ steps.verify.outputs.report-path }}
            ${{ steps.verify.outputs.json-report-path }}
            ${{ steps.verify.outputs.junit-report-path }}
```

디렉터리 전체 검사는 기본 체크아웃의 `HEAD`만으로 실행됩니다. PR에서 추가하거나 변경한 ZIP만 검사하려면 위 체크아웃 단계의 `with`에 `fetch-depth: 2`를, 검증 단계의 `with`에 `changed-since: 'HEAD^1'`을 추가합니다. 기본 PR 체크아웃에서 `HEAD`는 머지 후보 커밋이고 첫 번째 부모는 기준 브랜치 커밋입니다. [디렉터리 검사 기준과 CLI 예제](#git-디렉터리에서-번들-찾기)

번들에 저장된 룰로 테스트까지 실행하려면 검증 단계의 `with`에 `replay: 'true'`를 추가하세요. 러너의 `PATH`에 `promtool`을 설치하거나 `promtool-path`에 실행 파일 경로를 지정합니다. 기본 해시 검사와 표본 검사에는 `promtool`이 필요하지 않습니다.

다른 커밋을 검사하려면 `bundle-ref`에 로컬에 있는 ref를 지정합니다. 저장소를 하위 디렉터리에 체크아웃했다면 `repo-path`에 해당 경로를 지정합니다. 특정 ZIP 목록을 검사하려면 `bundles`에 저장소 루트 기준 경로를 한 줄에 하나씩 적습니다. `bundle-dir`와 `bundles` 중 하나를 선택합니다.

필수 메트릭은 `bundle-required-metrics`에 한 줄에 하나씩 적습니다. ZIP마다 기준이 다르면 `bundle-coverage-policy`에 정책 경로를 지정합니다. 액션은 ZIP과 정책을 같은 커밋에서 읽습니다. [번들별 표본 검사 정책](#번들별-표본-검사-정책)

`summary-max-bundles`는 단계 요약에 표시할 최대 ZIP 수입니다. 기본값은 `25`이고 위 예제처럼 양의 정수로 바꿀 수 있습니다. 검사한 ZIP 수가 설정값 이하이고 전체 Markdown을 추가해도 단계 요약이 1 MiB 이하이면 리포트를 그대로 표시합니다. 한도를 넘으면 전체 판정 건수와 함께 실패한 ZIP부터 보여주고, 남은 공간에 통과한 ZIP을 표시합니다. 각 그룹에서는 원래 검사 순서를 유지합니다. [GitHub 단계 요약 한도](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-commands#step-isolation-and-limits)

기본적으로 액션은 실패한 ZIP마다 오류 주석(annotation)을 하나씩, 한 번에 최대 10개까지 표시합니다. 워크스페이스 안에 체크아웃한 저장소에서는 주석에 해당 ZIP의 경로도 지정합니다. 검증 단계의 `with`에 `annotations: 'false'`를 넣으면 주석을 끌 수 있습니다.

`passed` 출력은 모든 ZIP이 통과하면 문자열 `true`, 하나라도 실패하면 `false`입니다. 요약에서 줄여 표시한 긴 경로와 진단 문구는 `report-path`에서 전문을 확인할 수 있습니다. 위 업로드 단계는 검증이 실패해도 전체 Markdown, JSON, JUnit XML을 보관합니다. 잘못된 정책이나 Git ref로 검사를 시작할 수 없으면 단계 로그에서 원인을 확인할 수 있습니다.

#### 기준 번들로 PR 검사

기준 커밋에 장애 번들 ZIP이 있으면 각 ZIP의 테스트와 기준 룰을 적용할 수 있습니다. 기준 커밋과 후보 커밋을 모두 읽을 수 있게 체크아웃 단계에 `fetch-depth: 0`을 지정합니다. 아래 비교 단계는 두 번들의 표본 간격과 결제 번들의 최초 발화 지연을 검사합니다. [PR 비교 워크플로](#github-actions에서-pr-검사)

```yaml
- name: Compare alert rules from bundles
  id: compare
  uses: cynkai/incident-to-promtool@v0.25.0
  with:
    bundles: |
      tests/fixtures/payment-baseline.zip
      tests/fixtures/checkout-baseline.zip
    rule-files: |
      prometheus/payment.rules.yml
      prometheus/checkout.rules.yml
    timeline-alertname: PaymentErrorsHigh
    timeline-end: '10m'
    timeline-max-delay: '0s'
    timeline-bundle: tests/fixtures/payment-baseline.zip
    bundle-max-gap: '30s'
```

ZIP 하나를 비교할 때는 `bundle`, 여러 개면 `bundles`에 한 줄에 하나씩 경로를 적습니다. 비교에는 `bundle`, `bundles`, `fixture`, `fixtures` 중 하나를 선택합니다. 번들 비교에서는 ZIP을 `before-ref`(기본 `HEAD^1`)에서 읽고, `rule-files`에 지정한 공통 수정 룰을 `after-ref`(기본 `HEAD`)에서 읽습니다. 두 경로는 저장소 루트 기준이며, 룰 파일은 수정 커밋에 있으면 됩니다. [장애 재현 번들](#장애-재현-번들)

`bundle`과 `bundles`에는 `bundle-max-gap`과 `bundle-required-metrics`를 각각 또는 함께 지정할 수 있습니다. 필수 메트릭 이름은 `bundle-required-metrics`에 한 줄에 하나씩 적습니다. 모든 ZIP에 같은 기준을 적용하며, `steps.compare.outputs.bundle-coverage-passed`에 전체 판정을 문자열 `true` 또는 `false`로 제공합니다. 표본 간격이나 필수 메트릭 검사로 단계가 실패해도 비교 리포트와 이 출력을 읽을 수 있습니다. [번들의 표본 간격 검사](#번들의-표본-간격-검사)

ZIP마다 기준이 다르면 대신 `bundle-coverage-policy`에 정책 파일 경로를 지정합니다. [번들별 표본 검사 정책](#번들별-표본-검사-정책)

현재 PR의 기준 룰을 사용하려면 `bundle` 또는 `bundles`와 함께 `before-rule-files`와 `after-rule-files`를 모두 지정합니다. ZIP과 기준 룰은 `before-ref`, 수정 룰은 `after-ref`에서 읽습니다. 두 룰 목록은 저장소 루트 기준으로 한 줄에 하나씩 적습니다. 두 목록을 제공하는 방식과 ZIP에 담긴 기준 룰을 쓰는 `rule-files` 방식 중 하나를 선택합니다.

```yaml
with:
  bundle: tests/fixtures/payment-baseline.zip
  before-rule-files: |
    prometheus/payment.rules.yml
  after-rule-files: |
    prometheus/payment/alerts.yml
    prometheus/payment/recording.yml
  bundle-required-metrics: |
    payment_http_requests_total
  gate: regressions
```

## Kubernetes PrometheusRule로 테스트

Kubernetes 모드에는 PyYAML이 필요합니다. 아래 명령은 Python 가상 환경에서 실행할 수 있습니다. Helm 차트는 먼저 `helm template`으로 렌더링합니다.

```sh
python3 -m pip install 'PyYAML>=6,<7'
mkdir -p demo/generated
python3 incident_to_promtool.py export-rules demo/kubernetes/after.yml \
  --output-dir demo/generated/native
python3 incident_to_promtool.py demo/demo.json --matrix demo/incident.matrix.json \
  --rule-file demo/generated/native/rules-1.yml --output demo/generated/kubernetes.test.yml
python3 incident_to_promtool.py compare demo/generated/kubernetes.test.yml \
  --rule-format kubernetes --before demo/kubernetes/before.yml \
  --after demo/kubernetes/after.yml > demo/generated/kubernetes-review.md
```

`export-rules`의 출력 디렉터리는 새 경로여야 하며 상위 디렉터리는 미리 만듭니다. 입력에 등장하는 순서대로 리소스 하나당 `rules-1.yml`, `rules-2.yml` 형식의 `promtool` 룰 파일이 생성됩니다. 의존하는 기록 룰이 있으면 해당 매니페스트도 입력으로 제공하고, 테스트를 생성할 때 필요한 출력 파일을 `--rule-file`로 하나씩 지정하세요.

렌더링된 다중 문서 YAML, Kubernetes `v1/List`, `monitoring.coreos.com/v1`의 `PrometheusRuleList`를 읽을 수 있습니다. 같은 입력에 들어 있는 다른 종류의 리소스는 건너뜁니다. Git 커밋 간 비교에도 `--rule-format kubernetes`를 추가하고 `--rule-file`에 매니페스트 경로를 지정합니다.

검토를 통과한 후보와 배포용 매니페스트를 대조하려면 `export-candidate passing-rules.zip --check-current --expect candidate --rule-format kubernetes --against rendered.yml`을 실행하세요. 보고서에는 매니페스트 경로, 1부터 시작하는 문서·목록 항목 번호, 리소스에 기재된 네임스페이스와 이름이 표시됩니다. 비교 대상은 재생 때와 같은 방식으로 `spec.groups`에서 생성한 네이티브 YAML입니다. Kustomize는 룰 내부 키 순서를 바꿀 수 있으므로 최초 재생과 배포 검사에 모두 `kustomize build` 결과를 사용하세요. 공개 예제에서는 `metadata.resourceVersion`이 바뀐 재배포가 통과하고 `for: 2m`을 `4m`으로 바꾼 룰은 `drifted`로 판정됩니다. [재현 명령과 Action 설정](#verify-a-rendered-prometheusrule)

배포에서 경보가 빠지고 ConfigMap만 남으면 `--check-current`는 종료 코드 1과 `drifted` 보고서를 반환합니다. `manifests_without_rules`에서 어떤 입력 파일에 룰이 없었는지 확인하고, 같은 입력으로 `--diff`를 실행해 후보의 네이티브 룰을 복원할 수 있습니다. 내용이 완전히 비었거나 YAML이 깨져 있으면 입력 오류인 종료 코드 2를 반환합니다. [삭제된 경보의 보고서](demo/kubernetes/removed-rule.md)

여러 룰 중 어떤 경보가 빠졌는지 확인하려면 `--compare-rule-names candidate`를 추가하세요. 이름별 개수를 모든 파일과 그룹에 걸쳐 합산하므로, 중간 경보가 삭제돼 뒤쪽 룰의 위치가 바뀌어도 남아 있는 룰을 구분할 수 있습니다. JSON의 `rule_names.changes`에는 이름, 종류, 보관된 개수와 현재 개수가 기록됩니다. [결제 경보 하나가 빠진 예제](demo/kubernetes/missing-alert-name.md)

같은 이름의 룰에서 무엇이 바뀌었는지는 `--compare-rule-fields candidate`로 확인하세요. 그룹·종류·이름이 양쪽에서 하나씩 일치하면 PromQL 표현식과 경보 대기 시간의 이전 값과 현재 값을 표시합니다. 이 조합이 중복되거나 한쪽에 없으면 양쪽 개수를 표시합니다. [결제 경보의 임계값과 대기 시간이 바뀐 예제](demo/kubernetes/changed-rule-fields.md)

같은 검사로 라벨과 경보 주석의 변경도 키별로 볼 수 있습니다. 예제에서 두 룰 모두 5분 30초에 발화하지만, 수정된 룰은 `severity="warning"`과 런북 URL을 내보내 7분 시점의 기대값과 달랐습니다. 그룹 라벨과 룰 라벨에 같은 키가 있으면 룰에 지정된 값을 비교합니다. [경보 등급과 대응 안내가 바뀐 예제](demo/kubernetes/changed-rule-metadata.md)

평가는 매니페스트에 선언된 Prometheus 룰을 기준으로 합니다. Operator가 Prometheus에서 무시하는 Thanos Ruler 전용 `partial_response_strategy`는 내보낼 때 제외합니다. Operator admission 단계의 변경과 `enforcedNamespaceLabel` 적용은 범위 밖입니다. [Prometheus Operator API 문서](https://prometheus-operator.dev/docs/api-reference/api/)

## 내 Prometheus로 실행

`demo/demo.json`을 복사해 장애 시간과 메트릭, 룰 파일, 기대 동작을 바꿉니다. 기준 룰에서 기댓값을 가져오려면 [`record`를 사용하세요](#장애-기록으로-promtool-테스트-만들기). 아래는 설정을 저장소 루트의 `incident.json`에 저장한 경우입니다.

```sh
python3 incident_to_promtool.py incident.json \
  --prometheus-url http://localhost:9090 --output incident.test.yml
promtool test rules incident.test.yml
```

저장된 API 응답이 있을 때는 `--matrix`로 로컬에서 변환할 수 있습니다. Prometheus의 `/api/v1/query`에 범위 선택자를 보냈을 때 반환되는 원본 `matrix` 응답을 사용합니다. 인증이 필요한 서버에 연결할 때는 토큰 파일이나 환경 변수를 지정할 수 있습니다. [Prometheus 인증](#prometheus-인증)

Prometheus의 요청당 조회 한도에 걸리는 긴 캡처는 여러 요청으로 나눌 수 있습니다. [긴 캡처 구간 나눠 조회하기](#긴-캡처-구간-나눠-조회하기)

- `start`와 `end`는 시간대가 포함된 캡처 구간입니다. `start`를 테스트의 시각 기준으로 고정합니다. `start`는 장애보다 앞에 두고, 룰의 `rate(...[5m])` 같은 조회 범위와 `for` 상태를 평가할 수 있게 충분한 사전 구간을 포함하세요.
- `selectors`에는 룰 평가에 필요한 원본 시계열 선택자를 넣습니다. `sample_interval`은 시계열 격자 간격, `evaluation_interval`은 테스트의 단일 평가 간격입니다. 발화 시점을 대조하려면 평가 간격을 운영과 맞추고 `start`도 운영 룰 그룹의 평가 시점에 맞추세요. 평가 시점이 다른 그룹은 테스트를 따로 생성하세요.
- `expectations[].at`는 `start`부터 센 시간이며 평가 간격에 맞춰야 합니다. `alerts: []`이면 해당 시점에 발화가 없어야 합니다. 발화를 기대할 때는 해당 알람의 모든 최종 라벨과 펼쳐진 주석을 지정합니다. `alertname`은 별도 필드에 둡니다.
- `rule_files`는 설정 파일이 있는 디렉터리를 기준으로 적습니다. `--rule-file`로 바꿀 때는 현재 작업 디렉터리가 기준입니다. 출력 파일에는 출력 디렉터리 기준 상대 경로가 기록됩니다.

`"sample_interval": "auto"`는 `evaluation_interval`과 캡처 구간에 있는 모든 표본의 `start` 기준 시간 차이를 나누어떨어지게 하는 가장 큰 간격을 밀리초 단위로 계산합니다. 빈 슬롯까지 펼쳐 모든 시계열의 합이 200만 칸 이내라면 이 간격을 사용해 표본 시각을 그대로 보존합니다. `--round-up`만 함께 지정해도 같은 방식으로 계산합니다.

`auto` 전용 옵션인 `--max-shift`에 양수를 지정하면, 정확한 간격으로 200만 칸을 넘길 때 아래 조건을 만족하는 더 큰 간격 중 가장 촘촘한 간격을 선택합니다.

- 평가 간격이 선택한 간격의 배수이며, 전체 슬롯은 200만 칸 이내입니다.
- 표본을 앞으로 미루는 시간은 허용치 이내입니다. 모든 표본은 캡처 구간 안에 남고 같은 시계열의 서로 다른 표본은 각기 다른 칸에 들어갑니다.

`incident.json`에서 `"sample_interval": "auto"`를 설정한 뒤 실행합니다.

```sh
python3 incident_to_promtool.py incident.json --prometheus-url http://localhost:9090 \
  --max-shift 2ms --output incident.auto.test.yml
```

선택한 간격과 실제 최대 이동 시간이 출력되며 간격은 테스트 파일에도 기록됩니다. 표본 이동은 알람 판정 시각에 영향을 줄 수 있습니다. 조건에 맞는 간격이 없으면 캡처 구간을 줄이거나 `selectors`를 좁히세요.

`"30s"`처럼 간격을 직접 지정하면 평가 간격은 그 배수여야 하며, 기본 변환은 표본 시각이 격자에 맞아야 합니다. 명시적으로 `--round-up`을 쓰면 표본을 다음 격자로 미루고 최대 이동 시간을 표시합니다. 이때 `end`도 격자에 맞춰야 하고, 같은 시계열의 두 타임스탬프가 한 칸에 들어가면 더 촘촘한 간격이 필요합니다.

기본 설정은 유한한 실수 표본만 허용합니다. 장애 JSON 최상위에 `"allow_nonfinite_samples": true`를 추가하면 Prometheus가 반환한 문자열 `"NaN"`, `"+Inf"`, `"-Inf"`도 테스트와 번들에 보존합니다. JSON의 `nonfinite_samples`에서 종류별 개수를 확인할 수 있습니다. 이 값들도 수집된 표본이므로 필수 메트릭과 표본 간격 검사에 포함됩니다. 누락된 표본은 빈 구간으로 남고, 원본 조회 API는 내부 stale 표식을 제외하므로 `absent()`처럼 해당 시각에 의존하는 룰은 이 방식으로 정확히 재현하기 어렵습니다. [비유한 표본 검사 예제](#replay-nan-and-infinite-samples)

### 긴 캡처 구간 나눠 조회하기

라이브 테스트 생성 명령과 `snapshot`, `inspect`, `bundle`은 기본적으로 선택자마다 전체 캡처 구간을 한 번에 조회합니다. `--chunk-window DURATION`을 지정하면 각 Prometheus 요청의 조회 범위가 지정한 길이 이내가 되도록 캡처를 나눕니다. 양수 기간과 `--prometheus-url`이 필요하며, 인증과 TLS 옵션도 함께 쓸 수 있습니다. [Prometheus 인증](#prometheus-인증)

같은 라이브 명령에 `--split-on-limit`을 지정하면 Prometheus 표본 수 한도 초과 오류(HTTP 422, `errorType: execution`)가 발생한 범위만 밀리초 단위로 이등분해 시간순으로 다시 조회합니다. `--chunk-window`를 함께 지정하면 처음부터 그 길이가 요청당 상한이며, `--split-on-limit`만 지정하면 전체 구간부터 요청합니다. 1ms 구간에서도 표본 수 한도를 넘거나 다른 HTTP 오류나 데이터 오류가 발생하면 캡처를 중단합니다.

```sh
python3 incident_to_promtool.py snapshot incident.json \
  --prometheus-url http://localhost:9090 --chunk-window 15m --split-on-limit \
  --output incident.matrix.json
```

첫 요청의 조회 범위는 `start`보다 1ms 앞에서 시작해 `start` 시각의 표본을 포함합니다. 이후 각 요청은 바로 이전 구간의 끝 다음부터 현재 구간의 끝까지 조회합니다. 모든 요청이 성공해야 결과를 만들며, 실패하면 출력 파일을 생성하지 않습니다. 합친 표본의 원본 시각은 스냅샷과 ZIP 안의 `matrix` 응답에 보존됩니다. 표준 형식으로 저장한 스냅샷, 테스트, 번들은 오프라인에서도 쓸 수 있습니다.

### Prometheus 인증

`--bearer-token-file PATH`는 Prometheus에 연결하는 테스트 생성 명령과 `record`, `bundle`, `snapshot`, `inspect`, `plan-capture`에서 사용할 수 있습니다. `--prometheus-url`을 함께 지정합니다. `--matrix`는 저장된 응답을 읽는 오프라인 모드라 인증 정보를 생략합니다.

파일에는 RFC 6750 형식의 Bearer 토큰 하나를 넣습니다. 끝에 줄바꿈(LF 또는 CRLF) 하나를 둘 수 있습니다. 명령 실행당 한 번 읽으며, 마운트된 Kubernetes Secret의 심볼릭 링크 경로도 사용할 수 있습니다. 파일 옵션을 지정하면 파일이 우선합니다. 파일 옵션을 생략하면 `PROMETHEUS_BEARER_TOKEN` 환경 변수의 토큰을 사용합니다.

사설 CA나 자체 서명 인증서를 쓰는 Prometheus에는 같은 명령에서 `--ca-file PATH`로 PEM CA 파일을 지정할 수 있습니다. `--prometheus-url`에는 HTTPS 주소를 쓰고, Bearer 인증이 필요하면 `--bearer-token-file`도 함께 지정합니다. 지정한 CA는 시스템 기본 신뢰 목록에 추가되고, 서버 이름과 인증서 유효 기간도 계속 검증합니다.

```sh
python3 incident_to_promtool.py snapshot incident.json \
  --prometheus-url https://prometheus.example.com \
  --ca-file /etc/prometheus/tls/ca.crt \
  --bearer-token-file /var/run/secrets/prometheus/token \
  --output incident.matrix.json
```

`--ca-file`을 쓰면 HTTPS 리디렉션 대상의 인증서도 검증하며, HTTP로 향하는 리디렉션은 오류로 처리합니다. `urllib`은 원래 요청에만 인증 헤더를 붙이므로 `--prometheus-url`에는 최종 Prometheus HTTPS 기본 URL을 지정하세요.

#### 클라이언트 인증서로 연결 (mTLS)

클라이언트 인증을 요구하는 Prometheus에는 HTTPS `--prometheus-url`과 함께 `--client-cert-file PATH` 및 `--client-key-file PATH`를 지정합니다. 두 옵션은 함께 사용해야 합니다. 앞의 다섯 라이브 명령에서 지원하며, 파일에는 각각 PEM 인증서 체인과 암호화되지 않은 PEM 개인 키를 넣습니다. 서버 인증서와 호스트 이름도 검증합니다. 필요에 따라 `--ca-file`이나 `--bearer-token-file`을 추가할 수 있습니다.

아래는 클라이언트 인증서와 키를 읽기 전용 Kubernetes Secret으로 마운트한 예입니다.

```sh
python3 incident_to_promtool.py snapshot incident.json \
  --prometheus-url https://prometheus.example.com \
  --ca-file /etc/prometheus/tls/ca.crt \
  --client-cert-file /var/run/secrets/prometheus-client/tls.crt \
  --client-key-file /var/run/secrets/prometheus-client/tls.key \
  --output incident.matrix.json
```

mTLS를 쓰면 리디렉션은 원래 URL과 HTTPS 스킴, 호스트, 포트가 같을 때만 따릅니다. Bearer 토큰도 사용하는 경우 `--prometheus-url`에 최종 HTTPS 기본 URL을 지정하세요.

### 캡처할 시계열 계획

`plan-capture`는 알람 룰에 필요한 원본 시계열 선택자를 찾아줍니다. 저장소 루트의 Python 가상 환경에서 실행합니다.

```sh
python3 -m pip install '.[planner]'
python3 incident_to_promtool.py plan-capture demo/after.rules.yml \
  --alertname PaymentErrorsHigh --prometheus-url http://localhost:9090
```

Prometheus 룰 YAML은 위치 인자로 여러 개 지정할 수 있습니다. Prometheus와 같이 각 파일의 첫 문서를 읽습니다. 알람이 여러 개면 `--alertname`을 반복합니다. Kubernetes `PrometheusRule`은 [`export-rules`](#kubernetes-prometheusrule로-테스트)로 변환한 YAML을 입력으로 사용합니다.

이 명령은 PromQL 식을 Prometheus 3.x의 실험적 `/api/v1/parse_query`에 보내 구문을 분석합니다. Prometheus 3.9와 3.11에서 확인했습니다. 시계열 표본 조회는 이후 캡처 단계에서 실행합니다. [Prometheus 구문 분석 API](https://prometheus.io/docs/prometheus/latest/querying/api/#parsing-a-promql-expressions-into-a-abstract-syntax-tree-ast) · [Prometheus 인증](#prometheus-인증)

출력은 `schema_version`이 `1`인 JSON으로, 요청한 `alertnames`, 따라간 `recording_rules`, 캡처할 `selectors`를 담습니다. `selectors` 배열을 장애 설정에 복사하거나 [설정 파일 없이 `record --auto-selectors`로 바로 기록하세요](#prometheus에서-직접-기록하기). 상수식처럼 원본 시계열이 필요 없는 룰의 `selectors`는 빈 배열입니다. 룰 변경 전후에 참조하는 시계열이 달라지면 두 버전에서 얻은 선택자를 합쳐서 캡처하세요.

기록 룰을 참조하면 입력 파일에서 같은 이름의 메트릭을 생성하는 룰을 모두 따라갑니다. 예를 들어 `foo{service="pay"}`가 `bar{job="api"}`를 읽는 기록 룰 `foo`를 참조하면 `bar{job="api"}`를 제안합니다. 입력에서 빠진 기록 룰의 출력은 캡처 대상 메트릭으로 남습니다.

`--show-group-dependencies`를 추가하면 다른 그룹의 기록 룰을 참조하는 메트릭과 양쪽 그룹을 JSON의 `group_dependencies`에서 확인할 수 있습니다. 장애 JSON 최상위의 `"group_eval_order": ["paging", "recording"]`은 재생 시 두 그룹이 같은 시각에 평가되는 순서를 지정합니다. 실제 그룹 이름을 한 번씩 적으세요. 목록에 없는 그룹들의 순서는 정해지지 않고, 룰 파일에 없는 이름은 평가에 영향을 주지 않습니다. 운영 환경에서는 각 그룹이 별도로 평가됩니다. `demo --group-order` 예제에서는 기록 룰과 이를 읽는 경보를 한 그룹에 순서대로 배치해 최초 발화가 2분에서 1분으로 당겨집니다. [평가 순서 예제 실행](#replay-rule-group-order) · [실제 재생 결과](demo/group_order/review.md)

메트릭 이름이 없거나 하나로 확정되지 않는 선택자, `info()`, 순환 의존성, 내부 알람 상태 시계열은 오류로 처리합니다. 캡처의 `start`와 `end`는 범위 벡터와 하위 쿼리에 필요한 사전 구간, `offset`, `@`, 그룹의 `query_offset`, 알람의 `for`를 고려해 직접 정하세요.

### 원본 시계열 스냅샷

`snapshot`으로 장애 구간의 시계열을 저장해 두면, 이후 Prometheus 서버 연결 없이 테스트를 생성할 수 있습니다.

```sh
python3 incident_to_promtool.py snapshot incident.json \
  --prometheus-url http://localhost:9090 --output incident.matrix.json
python3 incident_to_promtool.py incident.json \
  --matrix incident.matrix.json --output incident.offline.test.yml
```

스냅샷 설정에는 시간대가 포함된 `start`와 `end`가 필요합니다. 서버에서 가져올 때는 `selectors`도 지정합니다. `sample_interval`, `evaluation_interval`, `rule_files`, `expectations`는 두 번째 명령에서 테스트를 생성할 때 채웁니다. 같은 구간을 재현할 수 있도록 `incident.json`도 스냅샷과 함께 보관합니다.

저장 파일은 Prometheus `matrix` 응답 형식이며, 지정 구간의 표본 시각을 밀리초 정밀도로 보존하고 라벨과 값을 그대로 담습니다. 저장된 응답을 합치려면 `snapshot`에 `--matrix part-a.matrix.json --matrix part-b.matrix.json`과 같이 입력을 반복 지정합니다. 같은 시계열에서 시각과 값이 일치하는 표본은 하나로 합칩니다. 구간 안에 표본이 없거나 같은 시각의 값이 충돌하거나, 응답에 경고 또는 네이티브 히스토그램이 있으면 오류로 처리합니다.

`--max-gap`을 지정하면 간격 검사를 통과한 캡처만 스냅샷으로 저장합니다. [파일 생성 전 표본 간격 검사](#파일-생성-전-표본-간격-검사)

### 장애 재현 번들

`record --bundle`은 한 번 캡처한 시계열로 [기준 룰의 기대 동작을 자동으로 기록](#zip-하나로-장애-재현하기)하고 검증한 뒤 아래와 같은 형식의 ZIP을 만듭니다. `--summary-format json`을 추가하면 번들의 `capture.json`과 같은 요약을 출력합니다.

`bundle`은 한 번 캡처한 시계열로 스냅샷과 테스트를 만들고, 오프라인에서 다시 실행할 파일을 ZIP 하나에 담습니다. `--output`에는 새 ZIP 경로를 지정합니다.

```sh
mkdir -p demo/generated
python3 incident_to_promtool.py bundle demo/alertmanager.incident.json \
  --matrix demo/incident.matrix.json --output demo/generated/payment.zip
unzip -q demo/generated/payment.zip -d demo/generated/payment
(cd demo/generated/payment && promtool test rules incident.test.yml)
```

시계열은 `--matrix`를 반복해 지정하거나 `--prometheus-url`로 가져옵니다. `--rule-file`을 반복해 설정의 룰 파일을 바꿀 수 있습니다. `--round-up`과 `--max-shift`는 테스트를 생성할 때와 같은 의미입니다.

`--max-gap`을 지정하면 간격 검사를 통과한 캡처만 번들로 저장합니다. [파일 생성 전 표본 간격 검사](#파일-생성-전-표본-간격-검사)

| 파일 | 내용 |
| --- | --- |
| `incident.json` | 룰을 번들 내부의 상대 경로로 지정하고 기대 동작을 `alerts`에 담은 오프라인 설정 |
| `incident.matrix.json` | 시각을 그대로 보존한 원본 시계열 스냅샷 |
| `incident.test.yml` | `promtool`에서 바로 실행할 테스트 |
| `capture.json` | 상대 테스트 경로, SHA-256, `generation_options` 배열을 담은 캡처 요약 |
| `coverage.json` | 캡처 구간의 표본과 간격에 대한 관측 결과 |
| `rules/rules-N.yml` | 사용한 룰 파일의 원본 바이트 |
| `manifest.json` | 번들 데이터 파일 전체의 SHA-256을 기록한 버전 1 매니페스트 |

Alertmanager 웹훅을 사용했다면 기대 동작에 쓰는 라벨과 주석만 오프라인 설정에 남습니다. Prometheus 조회 주소, 인증 토큰, 실시간 조회 선택자는 캡처 단계에서만 사용합니다.

압축을 푼 디렉터리에서 같은 버전의 CLI로 `incident.json`과 `incident.matrix.json`을 읽으면 테스트를 바이트 단위로 다시 생성할 수 있습니다. 출력은 같은 디렉터리 안에 새 파일로 지정하고, 생성에 사용한 옵션은 `capture.json`의 `generation_options`에 기록된 그대로 전달합니다.

공유 전에는 라벨 이름과 개수를 확인한 뒤 [필요한 값만 가린 새 ZIP](#공유-전-라벨-값-가리기)을 만들 수 있습니다.

#### 번들 전체 검증

새 번들의 `manifest.json`은 `schema_version`이 `1`이며, `files`는 번들 데이터 파일 경로를 각각의 SHA-256에 대응시킵니다. `capture.json`의 `bundle_manifest_version`은 해당 ZIP에 `manifest.json`이 필요하다는 표시입니다.

위 예제로 만든 ZIP을 Python CLI만으로 바로 검사할 수 있습니다. 기본 출력은 Markdown입니다. `--format json`의 `schema_version`은 `1`이며, `bundle_path`와 `verified_files`에 ZIP 경로와 검증한 파일 목록을 기록합니다.

```sh
python3 incident_to_promtool.py verify-bundle demo/generated/payment.zip --format json
```

전체 검증에는 `manifest.json`이 필요합니다. 종료 코드는 검증을 통과하면 `0`, 형식이 잘못됐거나 파일과 해시가 일치하지 않으면 `2`입니다. 이 검사는 ZIP 내부 파일과 동봉된 해시의 일치 여부를 확인합니다. 작성자와 배포 출처를 확인하려면 신뢰할 수 있는 서명이나 별도의 출처 기록이 필요합니다.

해시가 일치해도 룰이 기대한 대로 발화하는지는 별도로 검사해야 합니다. `--replay`를 추가하면 각 번들의 해시를 먼저 검증하고, 저장된 룰과 테스트를 임시 디렉터리에서 `promtool`로 재생합니다. 재생 결과가 기대와 다르면 `1`, 실행 오류가 나면 `2`로 종료합니다. 실행 파일은 `PATH`에서 찾으며 `--promtool /path/to/promtool`로 직접 지정할 수 있습니다.

```sh
python3 incident_to_promtool.py verify-bundle demo/generated/payment.zip --replay --format json
```

JSON의 `replay`에는 통과 여부(`passed`), 일치한 검사 수(`matched`), 전체 검사 수(`total`)가 들어갑니다. `mismatches`는 불일치한 검사마다 테스트 그룹 번호(`group`), 경보 이름(`alertname`), 시작부터 경과한 밀리초(`offset_ms`)를 표시합니다. 재생은 표본 검사, 여러 ZIP, Git 커밋 및 디렉터리 검사와 함께 쓸 수 있습니다.

`--max-gap` 또는 `--require-metric`을 지정하면 전체 파일의 SHA-256을 확인한 뒤 원본 표본에 해당 검사를 적용합니다. 이름을 여러 개 확인하려면 `--require-metric`을 반복합니다. `--format json`에는 [`inspect`와 같은 구조](#시계열-표본-간격-확인)의 `coverage`가 추가됩니다.

```sh
python3 incident_to_promtool.py verify-bundle demo/generated/payment.zip \
  --max-gap 30s --require-metric payment_http_requests_total --format json
```

결제 번들은 두 검사를 통과합니다. 제한을 `29s`로 바꾸면 간격 초과를, `--require-metric up`을 추가하면 메트릭 누락을 보고하고 `1`로 종료합니다. 원본 구간이 비어도 판정을 보고하고 `1`로 종료합니다. 매니페스트 누락, 해시 불일치, 잘못된 원본 설정이나 표본은 입력 오류 `2`로 처리합니다.

##### 여러 번들 검증

`verify-bundle`에 ZIP 경로를 여러 개 지정하면 입력 순서대로 각 ZIP의 매니페스트에 기록된 모든 파일의 SHA-256을 검증합니다. 아래 명령은 예제에서 내보낸 두 ZIP을 설치한 Python CLI로 검사합니다. [예제 ZIP 만들기](#번들-표본-검사-예제)

```sh
cd coverage-example
incident-to-promtool verify-bundle complete.zip sparse.zip \
  --bundle-coverage-policy coverage.policy.json \
  --json-report verification.json --junit-report verification.xml
```

`compare-bundle`과 같은 정책을 사용하며 `source`는 명령에 적은 ZIP 경로와 정확히 맞춥니다. 두 ZIP 모두 해시 검증을 통과합니다. `sparse.zip`의 표본 공백은 `60s`로 `45s` 제한을 넘어 명령은 `1`로 종료합니다. 모든 ZIP에 같은 기준을 적용하려면 `--max-gap`이나 반복 가능한 `--require-metric`을 지정합니다. 두 옵션은 함께 쓸 수 있습니다.

Git에 보관한 ZIP은 `--bundle-ref 'HEAD^1'`과 같이 커밋을 지정해 검증합니다. ZIP과 정책을 같은 확정 커밋에서 읽으며 경로는 저장소 루트 기준입니다. 다른 Git 저장소를 사용하려면 `--repo DIR`을 함께 지정합니다.

ZIP 하나는 기본적으로 단일 번들 형식으로 출력합니다. `--batch`를 지정하면 ZIP이 하나여도 일괄 형식을 사용하며 해당 ZIP의 누락이나 손상도 결과에 포함합니다. 일괄 JSON의 최상위 `passed`는 전체 통과 여부입니다. `summary`에는 전체 `total`, 통과 `passed`, 표본 검사 실패 `coverage_failed`, 오류 `errors` 건수가 들어갑니다. 입력 순서대로 나열한 `bundles`의 각 항목에는 `bundle_path`와 `status`가 있습니다. 기본 `status`는 `passed`, `coverage_failed`, `error` 중 하나입니다.

`--replay`를 쓰면 재생한 각 항목에 `replay`가 추가됩니다. 재생만 실패한 ZIP은 `replay_failed`, 표본 검사와 재생이 모두 실패한 ZIP은 `coverage_and_replay_failed`로 표시하고 `summary`에도 같은 이름으로 집계합니다. 각 ZIP은 한 번만 셉니다.

정책을 사용하면 JSON의 `policy`에 경로 `path`, 파일 바이트의 `sha256`, Git에서 읽었을 때의 `commit`을 담습니다. Git 검증에는 ZIP을 읽은 `bundle_commit`도 포함됩니다.

위 명령은 Markdown을 표준 출력에 표시하고, 같은 검사 결과를 JSON과 JUnit XML로 저장합니다. `--json-report`와 `--junit-report`는 각각 또는 함께 쓸 수 있으며 서로 다른 새 파일 경로를 지정합니다. JUnit에는 ZIP마다 무결성 테스트 케이스가 하나 있습니다. 무결성을 확인한 ZIP은 요청한 표본 간격과 필수 메트릭 검사마다 테스트 케이스가 추가됩니다. `--replay`를 쓰면 `Bundle replay`에 재생한 ZIP당 테스트 케이스가 하나씩 추가됩니다. ZIP 오류는 `<error>`, 표본 기준 실패와 재생 불일치는 `<failure>`로 기록됩니다.

최대 간격이 한도를 넘으면 실패 메시지에 해당 시계열과 가장 긴 공백의 시작·종료 시각(UTC)이 나옵니다. 공백은 캡처 시작부터 첫 표본까지(`leading gap`), 두 표본 사이(`inter-sample gap`), 마지막 표본부터 캡처 종료까지(`trailing gap`) 중 하나입니다. 표본이 하나도 없으면 확인한 캡처 구간을 표시합니다.

일괄 검증은 ZIP 하나에 오류가 있어도 나머지를 끝까지 검사하고 요청한 리포트를 저장합니다. 종료 코드는 ZIP이나 실행 오류가 하나라도 있으면 `2`, 오류 없이 표본 검사나 재생에서 실패하면 `1`, 모두 통과하면 `0`입니다. 공통 옵션이나 정책이 잘못됐거나 출력 파일을 만들 수 없으면 표준 오류에 원인을 표시하고 `2`로 종료하며 새 리포트는 생성하지 않습니다.

##### Git 디렉터리에서 번들 찾기

```sh
incident-to-promtool verify-bundle --bundle-dir incidents --max-gap 45s
incident-to-promtool verify-bundle --bundle-dir incidents --changed-since 'HEAD^1' \
  --bundle-coverage-policy policies/incidents.json --format json
```

`--bundle-dir`는 저장소 루트 기준의 디렉터리 이름이며 `.`은 저장소 전체를 가리킵니다. 기본 후보 커밋은 `HEAD`입니다. 다른 커밋은 `--bundle-ref`, 다른 저장소는 `--repo`로 지정합니다. 하위 디렉터리까지 탐색해 확장자가 `.zip`인 파일을 대소문자 구분 없이 찾아 Git 경로순으로 검사합니다. 디렉터리 검증에 쓰는 ZIP 경로는 UTF-8이어야 합니다. ZIP 경로가 심볼릭 링크면 해당 항목에 오류를 기록합니다.

전체 디렉터리를 검사할 때는 커밋의 파일 목록을 한 번 조회하고 ZIP을 하나씩 읽습니다. Linux에서 서로 다른 작은 결제 장애 ZIP 384개(합계 약 1 MiB)에 `--max-gap 30s`와 필수 메트릭 검사를 적용했습니다. 같은 저장소에서 이전 버전(`214f2cd`)과 교대로 5회 측정한 실행 시간 중앙값은 1.56초에서 0.34초로 줄었고, 검증 중 Git 프로세스 실행 횟수는 770회에서 3회로 줄었습니다.

`--changed-since BASE`는 지정한 두 커밋의 트리를 직접 비교합니다. 후보에 추가된 경로와 내용·파일 모드가 바뀐 ZIP을 선택하며 이름을 바꾼 ZIP은 새 경로로 검사합니다. 삭제한 경로는 후보 목록에서 빠집니다. 후보 디렉터리에 ZIP이 하나도 없으면 오류 `2`입니다. ZIP이 있지만 변경된 대상이 없으면 검사 건수가 0인 리포트를 출력하고 `0`으로 종료합니다.

`--bundle-coverage-policy`는 후보 디렉터리의 모든 ZIP과 대조합니다. 정책 파일이 새로 추가되거나 바뀌면 모든 ZIP을 다시 검사합니다. 공통 옵션 `--max-gap`이나 `--require-metric`을 바꿔 기존 ZIP에도 적용할 때는 디렉터리 전체 검사를 실행합니다. JSON의 `selection.directory`와 `selection.available`은 탐색 경로와 발견한 ZIP 수이고, `summary.total`은 이번 검사 건수입니다. `--changed-since`를 쓰면 `selection.base_commit`에 기준 커밋을, 파일 정책도 함께 쓰면 `selection.policy_changed`에 정책 변경 여부를 기록합니다.

#### 번들에서 룰 변경 비교

`compare-bundle`은 ZIP에서 테스트를 바로 읽습니다. 기본 비교에는 ZIP에 담긴 기준 Prometheus 룰을 사용합니다. 번들 내부 `capture.json`에 기록된 테스트의 SHA-256을 확인하고, 같은 테스트로 기준 룰과 수정 룰을 비교합니다. 매니페스트가 있는 번들에서는 `incident.test.yml`과 `capture.json`을 매니페스트와 대조합니다. ZIP에 담긴 기준 룰을 사용하면 해당 룰도 대조합니다. 기존 ZIP도 `capture.json`의 테스트 해시로 검증해 비교할 수 있습니다. [번들 전체 검증](#번들-전체-검증)

```sh
mkdir -p demo/generated
python3 incident_to_promtool.py bundle demo/alertmanager.incident.json \
  --matrix demo/incident.matrix.json --rule-file demo/before.rules.yml \
  --output demo/generated/payment-baseline.zip
python3 incident_to_promtool.py compare-bundle demo/generated/payment-baseline.zip \
  --after demo/after.rules.yml --json-report demo/generated/payment-comparison.json
```

결제 예제에서 기준 룰은 검사 2개 중 1개를 충족하고, 수정 룰은 2개 모두 충족합니다. 수정 룰 파일이 여러 개면 `--after`를 반복합니다. 수정 룰이 Kubernetes `PrometheusRule`이면 `--rule-format kubernetes`를 추가합니다. ZIP의 기준 룰은 Prometheus 룰 형식으로 읽습니다.

파일 비교와 Git 비교 모두 ZIP 경로를 위치 인자로 여러 개 지정할 수 있습니다. 각 ZIP의 테스트를 입력 순서대로 실행합니다. 기본 비교에서는 ZIP마다 자기 기준 룰을 사용하고, 모든 ZIP에 동일한 수정 룰을 적용합니다. 같은 ZIP 경로를 반복하거나 배치에 잘못된 입력이 있으면 종료 코드 `2`로 처리합니다. 리포트는 비교를 완료한 배치에 대해 생성됩니다.

전체 집계와 번들별 결과를 Markdown으로 표준 출력에 보냅니다. JSON은 `--json-report`, JUnit XML은 `--junit-report`로 저장합니다. 게이트는 `compare`와 같은 `strict`와 `regressions`를 지원합니다. 종료 코드는 게이트 통과 `0`, 게이트 실패 `1`, 입력 또는 실행 오류 `2`입니다. [룰 변경 전후 비교](#룰-변경-전후-비교) · [JUnit XML 리포트](#junit-xml-리포트)

JSON에는 ZIP 하나를 비교할 때 기존 `bundle` 객체를, 여러 개면 `bundles` 배열을 기록합니다. `bundles`와 `fixtures`는 입력 순서대로 대응합니다. 각 번들 항목에는 ZIP 경로 `path`와 ZIP 내부의 기준 룰 경로 목록 `rule_files`가 있습니다. `fixtures` 항목의 `path`와 `capture_summary`는 각각 `ZIP!incident.test.yml`, `ZIP!capture.json` 형식입니다.

ZIP에 담긴 기준 룰로 Git 비교를 하려면 `--bundle-ref`, `--after-ref`, `--rule-file`을 함께 지정합니다. ZIP과 룰 경로는 저장소 루트 기준입니다. 수정 룰이 여러 개면 `--rule-file`을 반복하고, 다른 저장소에서 읽으려면 `--repo DIR`을 지정합니다.

```sh
python3 incident_to_promtool.py compare-bundle \
  tests/fixtures/payment-baseline.zip tests/fixtures/checkout-baseline.zip \
  --bundle-ref 'HEAD^1' --after-ref HEAD \
  --rule-file prometheus/payment.rules.yml --rule-file prometheus/checkout.rules.yml \
  --json-report review.json
```

여러 ZIP을 지정하면 Git 프로세스 하나가 `--bundle-ref`의 ZIP 내용을 입력 순서대로 읽습니다. JSON의 `commits.before`는 ZIP을 읽은 커밋, `commits.after`는 수정 룰을 읽은 커밋입니다.

##### 현재 기준 룰로 비교

번들을 만들 때 실패했던 검사를 이후 수정했고, 새 변경이 그 문제를 재현한다고 가정합니다. 캡처 당시 룰을 기준으로 삼으면 `regressions` 게이트는 이를 기존 실패로 집계합니다. 현재 PR의 기준 룰을 적용하면 새로 실패한 검사로 잡을 수 있습니다.

로컬 파일로 비교할 때는 `--before`와 `--after`에 각 룰을 지정합니다. 둘 다 반복할 수 있습니다. 결제 예제에서 문제를 고친 룰을 현재 기준으로 사용하면, 예전 룰을 다시 적용하는 변경이 회귀로 판정됩니다.

```sh
python3 incident_to_promtool.py compare-bundle demo/generated/payment-baseline.zip \
  --before demo/after.rules.yml --after demo/before.rules.yml --gate regressions
```

Git 비교에서는 `--bundle-ref`와 `--after-ref`를 지정하고, `--before-rule-file`과 `--after-rule-file`로 양쪽 룰 경로를 제공합니다. 두 룰 옵션은 반복할 수 있습니다. ZIP과 기준 룰은 `--bundle-ref`에서 읽고, 수정 룰은 `--after-ref`에서 읽습니다. 각 경로는 저장소 루트 기준입니다. 양쪽 경로를 제공하는 방식과 ZIP에 담긴 기준 룰을 쓰는 `--rule-file` 방식 중 하나를 선택합니다.

```sh
python3 incident_to_promtool.py compare-bundle tests/fixtures/payment-baseline.zip \
  --bundle-ref 'HEAD^1' --after-ref HEAD \
  --before-rule-file prometheus/payment.rules.yml \
  --after-rule-file prometheus/payment/alerts.yml \
  --after-rule-file prometheus/payment/recording.yml --gate regressions
```

외부 룰 목록은 모든 ZIP에 공통으로 적용합니다. `--rule-format kubernetes`는 외부 기준 룰과 수정 룰 모두에 적용합니다. JSON 최상위 `rule_files.before`와 `rule_files.after`에는 실제 비교에 사용한 외부 룰 경로가 기록됩니다. `bundle.rule_files`와 `bundles`의 각 `rule_files`는 ZIP에 담긴 룰 멤버 경로입니다.

##### 번들의 최초 발화 지연 검사

`compare-bundle`에서 `--timeline-alertname`, `--timeline-end`와 함께 `--timeline-max-delay`, `--timeline-quiet-through`, `--timeline-fire-by`, `--timeline-resolve-by`, `--timeline-max-refires`, `--timeline-max-firing-instances`, `--timeline-max-distinct-instances` 중 하나 이상을 지정하면 체크포인트 검사에서 검증한 테스트와 룰로 지정한 타임라인 조건을 검사합니다. ZIP에 보관한 기준 룰과 외부 기준 룰 모두 사용할 수 있습니다.

```sh
python3 incident_to_promtool.py compare-bundle demo/generated/payment-baseline.zip \
  --after demo/after.rules.yml --timeline-alertname PaymentErrorsHigh \
  --timeline-end 10m --timeline-max-delay 0s --timeline-fire-by 7m \
  --json-report demo/generated/payment-timing.json
```

여러 ZIP을 비교할 때는 `--timeline-bundle`에 입력 목록의 ZIP 경로 하나를 그대로 적습니다. ZIP 하나를 비교할 때는 그 파일을 기본으로 선택합니다.

JSON의 `timeline`에는 선택한 `bundle`, 기준 룰의 출처 `baseline_source`(`bundle` 또는 `rules`), 실제 비교한 `rule_files.before`와 `rule_files.after`를 기록합니다. ZIP의 기준 룰을 사용하면 `before` 목록은 번들 내부의 룰 멤버 경로입니다. Git 비교에서는 `timeline.fixture_commit`에 ZIP에서 테스트를 읽은 커밋을 기록합니다. [PR에서 최초 발화 지연 검사](#pr에서-최초-발화-지연-검사)

##### 번들의 표본 간격 검사

`compare-bundle --bundle-max-gap`은 각 ZIP에 담긴 원본 표본에 양수 간격 제한을 적용합니다. `--bundle-require-metric NAME`을 반복하면 각 ZIP에서 지정한 메트릭을 모두 확인합니다. 두 옵션은 각각 또는 함께 사용할 수 있습니다. 매니페스트와 대조한 `incident.json`에서 캡처 구간을 읽고, `incident.matrix.json`에서 격자 이동 전 표본을 읽습니다. Git 비교에서는 `--bundle-ref`의 ZIP에서 읽습니다. 매니페스트가 있는 기존 ZIP에 적용할 수 있으며, `coverage.json`의 기록과 관계없이 이번에 지정한 기준을 적용합니다. 공백이 제한과 같으면 통과합니다.

```sh
python3 incident_to_promtool.py compare-bundle demo/generated/payment-baseline.zip \
  --after demo/after.rules.yml --bundle-max-gap 29s \
  --json-report demo/generated/payment-coverage.json \
  --junit-report demo/generated/payment-coverage.xml
```

이 예제에서 수정 룰은 체크포인트 두 개를 충족합니다. 원본 표본의 `30s` 간격이 `29s` 제한을 넘겨 비교는 `1`로 종료합니다. 표본 검사에 실패해도 유효한 번들의 룰 비교를 실행하고 리포트를 생성합니다. 매니페스트가 없거나 원본 파일을 검증할 수 없으면 입력 오류 `2`로 처리합니다.

표본 검사 옵션을 지정하면 JSON에 전체 판정 `passed`와 번들별 결과 `checks`를 담은 `bundle_coverage`가 추가됩니다. 선택한 검사에 따라 `max_gap_ms`에 간격 제한을, `required_metrics`에 필수 메트릭 이름 목록을 기록합니다. `checks`의 각 항목에는 ZIP 경로 `path`와 `inspect` 형식의 `coverage`가 있습니다. JUnit XML은 간격과 메트릭 누락 판정을 `Bundle sample coverage` 스위트에 기록합니다. [기준 번들로 PR 검사](#기준-번들로-pr-검사)

##### 번들별 표본 검사 정책

`compare-bundle --bundle-coverage-policy PATH`는 ZIP마다 다른 표본 검사 기준을 적용합니다. JSON의 `schema_version`은 `1`입니다. `checks`에 비교할 ZIP을 각각 한 번씩 적고 `source`는 명령에 적은 경로와 정확히 맞춥니다. ZIP 하나를 비교할 때는 `source`를 생략할 수 있습니다. 각 검사에 양수 기간 `max_gap`, 비어 있지 않은 메트릭 이름 목록 `required_metrics` 중 하나 이상을 지정합니다. 원본 표본의 공백이 모두 `max_gap` 이하면 간격 검사를 통과합니다. 정책에서 ZIP을 빠뜨리거나 중복해 적거나 비교 대상에 없는 ZIP을 적으면 입력 오류 `2`로 처리합니다.

위의 `payment-baseline.zip`을 먼저 만들고, 같은 결제 데이터를 사용하는 타임라인 예제 번들을 추가합니다.

```sh
python3 incident_to_promtool.py bundle demo/timing.incident.json \
  --matrix demo/incident.matrix.json --output demo/generated/payment-timing.zip

cat > demo/generated/payment-coverage.policy.json <<'JSON'
{
  "schema_version": 1,
  "checks": [
    {"source": "demo/generated/payment-baseline.zip", "max_gap": "30s", "required_metrics": ["payment_http_requests_total"]},
    {"source": "demo/generated/payment-timing.zip", "max_gap": "45s"}
  ]
}
JSON

python3 incident_to_promtool.py compare-bundle \
  demo/generated/payment-baseline.zip demo/generated/payment-timing.zip \
  --after demo/after.rules.yml \
  --bundle-coverage-policy demo/generated/payment-coverage.policy.json \
  --json-report demo/generated/payment-policy-review.json
```

두 ZIP 모두 정책을 통과합니다. 두 번째 ZIP의 `max_gap`을 `29s`로 바꾸면 해당 ZIP의 표본 검사만 실패하고 비교는 `1`로 종료합니다. 새 JSON 리포트 경로로 다시 실행하면 룰 비교 결과와 실패한 검사를 함께 확인할 수 있습니다.

표본 검사는 `--bundle-coverage-policy`와 공통 옵션(`--bundle-max-gap`, `--bundle-require-metric`) 중 한 방식으로 설정합니다. 발화 시간 검사는 함께 실행할 수 있습니다. 파일 비교의 상대 경로는 현재 디렉터리를 기준으로 합니다. Git 비교는 `--bundle-ref`의 정책과 ZIP을 읽으며, 경로는 저장소 루트 기준입니다. JSON의 `bundle_coverage.policy`에 정책 경로 `path`, 파일 바이트의 `sha256`, Git에서 읽었을 때의 `commit`이 들어갑니다. 각 번들이 적용받은 기준은 `bundle_coverage.checks`의 해당 `coverage`에서 확인합니다.

GitHub Actions는 `before-ref`에서 ZIP과 정책을 읽습니다. 아래 예제에서는 두 ZIP과 정책을 기준 커밋의 `tests/fixtures/` 아래에 보관하고 정책의 `source`를 `bundles`에 적은 경로와 맞춥니다. `bundle-coverage-policy`와 공통 입력(`bundle-max-gap`, `bundle-required-metrics`) 중 한 방식을 선택합니다.

```yaml
- name: Compare alert rules and bundle coverage policy
  id: compare
  uses: cynkai/incident-to-promtool@v0.25.0
  with:
    bundles: |
      tests/fixtures/payment-baseline.zip
      tests/fixtures/payment-timing.zip
    rule-files: demo/after.rules.yml
    bundle-coverage-policy: tests/fixtures/payment-coverage.policy.json
```

### 시계열 표본 간격 확인

`inspect`는 캡처 구간에서 관측된 시계열별로 표본 수, 첫 표본과 마지막 표본의 UTC 시각, 구간 양끝의 공백, 연속된 두 표본 사이의 최장 간격을 보고합니다. 간격은 실제 표본 시각으로 계산합니다. 기본 출력은 Markdown이고, `--format json`은 간격의 시작과 끝도 기록합니다.

```sh
python3 incident_to_promtool.py inspect demo/demo.json \
  --matrix demo/incident.matrix.json --max-gap 30s
```

저장 응답은 `--matrix`를 반복해 지정할 수 있습니다. 서버에서 조회할 때는 시간대가 있는 `start`와 `end`, `selectors`를 설정하고 `--prometheus-url`을 사용합니다.

`--max-gap`에 양수 기간을 지정하면 첫 표본 전, 표본 사이, 마지막 표본 후의 공백 중 하나라도 제한을 초과할 때 실패합니다. 구간에 표본이 하나도 없을 때도 이 검사는 실패합니다. 검사 옵션을 모두 생략하면 빈 구간을 포함한 관측 결과를 그대로 보고합니다. 종료 코드는 검사 통과 또는 관측 결과만 보고할 때 `0`, 검사 실패 `1`, 잘못된 입력 `2`입니다.

#### 파일 생성 전 표본 간격 검사

테스트 생성 명령과 `record`, `snapshot`, `bundle`도 `--max-gap`으로 같은 검사를 실행합니다. 라이브 조회와 저장된 `--matrix` 입력 모두에서 격자에 맞추기 전 관측된 시계열의 원본 시각으로 공백을 계산합니다. 공백이 제한과 같으면 통과합니다. 표본이 없거나 공백 하나라도 제한을 넘으면 출력 파일을 쓰기 전에 중단하고 종료 코드 `1`을 반환합니다. 시계열별로 어떤 공백이 검사에 걸렸는지 보려면 같은 입력으로 `inspect --max-gap`을 실행합니다.

```sh
mkdir -p demo/generated
python3 incident_to_promtool.py demo/demo.json \
  --matrix demo/incident.matrix.json --max-gap 30s \
  --summary-format json --output demo/generated/payment.covered.test.yml
```

검사를 통과하면 테스트 생성의 JSON 요약과 번들의 `capture.json`에 `coverage_gate`를 기록합니다. 여기에는 `max_gap_ms`와 `passed`가 들어갑니다. 번들의 `coverage.json`에는 검사 결과와 시계열별 간격을 담고, `capture.json`의 `generation_options`에 `--max-gap`을 기록해 재생성에도 적용합니다. 스냅샷은 Prometheus `matrix` 형식으로 저장합니다.

#### 필수 메트릭 확인

`inspect`, 테스트 생성 명령, `record`, `snapshot`, `bundle`, `verify-bundle`에서 `--require-metric NAME`을 반복해 캡처에 필요한 메트릭을 지정합니다. 각 이름과 `__name__`이 정확히 일치하는 시계열 중 하나에서 캡처 구간 안의 원본 표본이 하나 이상 관측되면 통과합니다. `allow_nonfinite_samples`를 켜면 `NaN`이나 무한대인 표본도 포함합니다. 구간 안에서 관측이 이어졌는지는 `--max-gap`으로 확인합니다.

UTF-8 이름도 Prometheus에 저장된 값 그대로 검사합니다. 예를 들어 `plan-capture`가 계산한 선택자 `{__name__="system.cpu.utilization","cpu.mode"="user"}`에서 표본을 수집한 경우, 필수 메트릭은 `--require-metric system.cpu.utilization`으로 지정하세요. 공백이 있거나 숫자로 시작하는 이름은 셸에서 JSON 문자열을 한 인자로 전달합니다. 예를 들어 `--require-metric '"9 requests"'`는 이름이 정확히 `9 requests`인 메트릭을 검사합니다. [OpenTelemetry 캡처로 확인하기](#capture-a-metric-with-a-utf-8-name)

```sh
python3 incident_to_promtool.py inspect demo/demo.json \
  --matrix demo/incident.matrix.json --max-gap 30s \
  --require-metric payment_http_requests_total --require-metric up --format json
```

이 명령은 저장된 표본만 읽습니다. `30s` 간격 검사와 `payment_http_requests_total` 확인은 통과합니다. 필수 이름 `up`이 누락되어 종료 코드는 `1`입니다. JSON의 `required_metrics`에 확인한 이름 `names`, 누락한 이름 `missing`, 판정 `passed`가 표시됩니다. 테스트 생성, `record`, `snapshot`, `bundle`은 메트릭이 누락되면 파일을 쓰기 전에 중단하고 `1`로 종료합니다. 검사에 통과하면 테스트 생성 요약과 번들의 `capture.json`에 `required_metrics`를 기록합니다. 번들의 `generation_options`에도 필수 메트릭 옵션을 기록합니다. [번들 전체 검증](#번들-전체-검증)

### Alertmanager 웹훅으로 기대 동작 만들기

저장해 둔 Alertmanager v4 일반 웹훅 JSON에서 발화 알람의 라벨과 주석을 읽어 기대 동작을 만들 수 있습니다. `expectations`의 해당 항목에 `alertmanager_webhook`을 지정합니다. 상대 경로는 설정 파일 기준입니다. 같은 설정을 로컬 `--matrix`와 `--prometheus-url` 캡처에 모두 사용할 수 있습니다. [Alertmanager 웹훅 문서](https://prometheus.io/docs/alerting/latest/configuration/#webhook_config)

```json
{
  "at": "7m",
  "alertname": "PaymentErrorsHigh",
  "alertmanager_webhook": "alertmanager.webhook.json",
  "drop_labels": ["cluster"]
}
```

- `at`는 `startsAt`, `endsAt`과 별도로 지정합니다. 캡처 시작부터의 시간이며 캡처 구간 안의 평가 시점이어야 합니다.
- 상태가 `firing`이고 `alertname`이 일치하는 항목의 라벨과 주석을 기대 동작에 사용합니다. `alertname` 라벨은 항상 제거합니다. `drop_labels`는 웹훅에서만 붙은 외부 라벨이나 라우팅용 라벨을 제외하는 선택 항목입니다.
- 라벨을 제외한 뒤 라벨과 주석이 같은 알람은 하나로 합칩니다. 라벨이 같고 주석이 다르면 오류로 처리합니다.
- `resolved` 항목은 건너뜁니다. 일치하는 발화 알람이 없거나 `truncatedAlerts`가 0보다 큰 웹훅은 오류로 처리합니다. 조용해야 하는 시점은 `alerts: []`로 지정하세요.

규칙 템플릿이 `$externalLabels`나 `$externalURL`을 읽으면 장애 JSON 최상위에 Prometheus의 `external_labels`와 `external_url`을 필요한 만큼 지정하세요. `external_url`에는 규칙을 평가한 Prometheus의 공개 주소를 사용합니다. 웹훅의 `externalURL`은 Alertmanager 주소입니다. `promtool`은 이 값을 템플릿에 전달합니다. 예를 들어 규칙이 외부 `cluster` 값으로 `source_cluster`를 만들면 기대 라벨에 `source_cluster`를 넣고, 전달 시에만 붙은 `cluster`는 위 예제처럼 `drop_labels`로 제외하세요. [결제 경보 템플릿과 기대값](#replay-a-rule-that-uses-prometheus-external-labels-or-url)

라우팅, 사일런스, 억제 설정은 웹훅에 포함된 알람 집합에 영향을 줍니다. 선택한 평가 시점에 해당 알람에서 기대하는 발화 인스턴스 전체를 담은 웹훅을 사용하세요.

웹훅의 각 경보가 새 Alertmanager 설정에서 어느 수신자로 연결되는지는 `check-routing`으로 검사합니다. 예를 들어 결제 경보의 `severity`를 `page`에서 `warning`으로 바꾸면 최초 발화는 여전히 5분 30초지만, 예제 설정에서 수신자는 `payments-oncall`에서 `payments-triage`로 바뀝니다. [로컬에서 수신자 검사 실행](#check-which-alertmanager-receiver-matches)

설치한 CLI에서 `incident-to-promtool demo --routing`을 실행하면 결제 호출과 경고가 어느 수신자로 가는지 확인할 수 있습니다. `--output-dir routing-replay`를 더하면 웹훅과 설정, 변경별 JSON·JUnit 보고서, Alertmanager API 응답 예제와 라벨만 남긴 재생용 파일을 함께 저장합니다. [라우팅 데모 설치와 실행](#try-the-alertmanager-routing-demo)

저장한 웹훅이 없어도 `amtool alert query -o json`으로 현재 경보를 가져와 재생할 수 있습니다. `--verify-api-receivers`를 지정하면 현재 설정이 고른 수신자와 API가 경보별로 기록한 수신자가 일치하는지도 확인합니다. [운영 경보를 PR 검사에 연결하기](#capture-alerts-from-a-running-alertmanager)

운영 웹훅을 저장소에 추가할 때는 `prepare-routing-capture`로 경보별 라벨만 담은 JSON을 만들 수 있습니다. 기본값은 모든 라벨 값을 그대로 보존하므로 커밋할 값을 먼저 확인하세요. 결제 예제는 `--keep-label`로 `alertname`과 `severity`만 남기고, `--verify-config`로 지정한 두 설정에서 각 경보가 원본과 같은 수신자에게 연결되는지 검사합니다. [운영 웹훅을 라우팅 테스트로 만드는 예제](#prepare-a-webhook-for-routing-tests)

Alertmanager v4 웹훅의 `receiver`는 해당 알림을 받은 수신자 한 곳을 기록합니다. `--verify-webhook-receiver baseline.yml`로 장애 당시 설정을 지정하면, 웹훅에 포함된 모든 경보가 그 수신자를 선택하는지 확인합니다. `continue: true`로 감사용 수신자도 함께 선택하면 검사를 통과합니다. 배포한 설정이 Git에 있으면 `--verify-webhook-receiver-at "$DEPLOYED_SHA" alertmanager.yml`로 읽고, `--verify-config alertmanager.yml`로 작업 중인 파일에서도 라벨을 줄인 뒤 같은 결과가 나오는지 확인하세요. 기록과 불일치하면 종료 코드 `1`, 입력이 잘못되면 `2`이며 새 픽스처를 쓰기 전에 중단합니다. [결제 온콜 웹훅으로 재현하기](#verify-the-receiver-on-a-saved-webhook)

Grafana Alerting의 기본 웹훅은 `--input-format grafana-webhook`으로 읽습니다. `version`이 문자열 `"1"`이고 `truncatedAlerts`가 정수 `0`인 전체 알림을 사용하세요. `--minimize-labels`와 함께 기준·후보 설정을 각각 `--verify-config`로 지정하면 모든 경보의 수신자별 경로 매칭 횟수를 보존합니다. 결제 예제는 `pod`와 `tenant`를 제거하고, 온콜 경로가 한 번에서 두 번으로 늘어나는 현상을 재현하는 데 필요한 `cluster`를 남깁니다. `alertname`은 원본에 있으면 보존하며, 나중에도 필요한 라벨은 `--keep-label`로 지정할 수 있습니다. 커밋 전에는 남은 라벨 값도 확인하세요. [Grafana 웹훅으로 라우팅 변경 검사하기](#replay-a-grafana-webhook)

라우팅 설정을 바꾸는 PR에서는 `compare-routing` Action의 `webhook-dir`에 장애 웹훅을 모아 둔 폴더를 지정하세요. `webhook-ref`를 PR의 기준 커밋으로 고정하면 PR에서 삭제하거나 수정한 웹훅도 원래 내용으로 재생합니다. `include-webhook-ref`에 PR의 최신 커밋을 추가하면 이번에 새로 넣거나 고친 캡처까지 두 라우팅 설정으로 검사합니다. `fail-on: protected-removal`과 `protect-receivers`로 결제 당직 수신자를 지정하면 감사용 수신자를 정리하는 변경은 통과하고, 기존 결제 호출에서 당직 수신자가 빠지면 실패합니다. 기준 캡처에서 당직 수신자를 한 번도 거치지 않았다면 도구가 해당 이름을 알려줍니다. GitLab이나 Jenkins에서는 `--junit-report`로 각 경보를 테스트 케이스로 확인할 수 있습니다. [JUnit 적용 예제](#publish-routing-results-as-junit) · [결제 예제](#protect-an-on-call-receiver) · [PR에 적용할 워크플로](#run-the-receiver-check-on-pull-requests)

라우팅 검사가 실패하면 GitHub Checks에서 최대 10개 경보의 캡처 경로, 경보 번호, 실패한 검사 이름을 볼 수 있습니다. 전체 경보는 JSON 보고서에 남습니다. 로컬에서 같은 실패를 재현할 때는 보고서의 `before.commit`과 `after.commit`을 사용하세요. [같은 커밋으로 재현하기](#run-the-receiver-check-on-pull-requests)

수신자 이름이 그대로여도 결제 당직용 웹훅이 설정에서 빠질 수 있습니다. `--fail-on integration-removal`은 캡처한 경보가 기존 수신자를 잃거나, 계속 매칭되는 수신자에서 같은 종류의 알림 연동 수가 줄면 실패합니다. 결제 예제에서는 당직 수신자의 `webhook_configs`가 1개에서 0개로 줄어 호출만 실패하고 일반 경고는 통과합니다. [결제 웹훅 삭제 재현](#catch-a-removed-notification-integration)

온콜 웹훅 하나의 주소만 스테이징 주소로 바꾸면 수신자 이름과 웹훅 개수는 그대로입니다. `--fail-on webhook-target-removal`은 결제 호출이 기존 목적지를 잃었다고 표시합니다. 보고서에는 해당 수신자와 개수만 기록합니다. [웹훅 목적지 변경 재현](#catch-a-webhook-redirected-to-a-different-destination)

웹훅 주소를 유지하고 `send_resolved: false`로 바꾸면 장애 발생 알림은 계속 가지만 복구 알림이 끊깁니다. `--fail-on resolved-webhook-loss`는 기존 목적지에서 복구 알림을 잃는 경보를 PR에 표시합니다. [복구 알림 중단 재현](#catch-a-webhook-that-stops-sending-recovery-notifications)

결제 호출 하나가 같은 당직 수신자의 두 경로에 걸리면 `--fail-on duplicate-match-increase`가 매칭 수 증가를 찾아냅니다. 이 사례를 재현하는 캡처를 만들 때 `--verify-config overlap.yml --verify-match-counts`를 지정하면, `cluster` 라벨을 빼서 매칭 수가 두 번에서 한 번으로 줄어드는 것도 확인할 수 있습니다. [겹치는 라우팅 규칙 재현](#catch-overlapping-routes-to-the-same-receiver)

한 PR에서 웹훅 삭제와 중복 매칭을 함께 검사하려면 CLI에서 `--fail-on`을 두 번 지정하거나 Action의 `fail-on`에 검사 이름을 한 줄씩 적으세요. 결제 예제의 `combined.json`에는 호출 한 건에 실패 원인 두 가지가 기록되고 일반 경고는 통과합니다. `combined.junit.xml`에서도 두 경보 중 한 건만 실패합니다. [여러 검사를 함께 실행하는 예제](#check-several-routing-conditions-in-one-replay)

결제 예제는 조용한 시점을 수동으로 지정하고, 장애 시작 5분 시점의 발화 기대값은 합성 웹훅에서 읽습니다.

```sh
mkdir -p demo/generated
python3 incident_to_promtool.py demo/alertmanager.incident.json \
  --matrix demo/incident.matrix.json --output demo/generated/alertmanager.test.yml \
  --summary-format json > demo/generated/alertmanager.capture.json
python3 incident_to_promtool.py compare demo/generated/alertmanager.test.yml \
  --before demo/before.rules.yml --after demo/after.rules.yml \
  --capture-summary demo/generated/alertmanager.capture.json
```

### 캡처 요약 JSON

`--summary-format json`을 지정하면 기본 텍스트 요약 대신 JSON을 표준 출력으로 보냅니다. `--output`은 생성할 테스트 파일 경로입니다.

```sh
python3 incident_to_promtool.py incident.json --prometheus-url http://localhost:9090 \
  --output incident.capture.test.yml --summary-format json > capture.json
```

- `schema_version`은 `1`입니다. `fixture_path`와 `fixture_sha256`은 출력 파일의 경로와 SHA-256 해시입니다. `start`와 `end`는 UTC입니다.
- `evaluation_interval_ms`, `sample_interval_ms`, `max_shift_ms`, `max_shift_limit_ms`는 평가 간격, 선택한 표본 간격, 실제 최대 이동, 이동 허용치를 밀리초로 기록합니다. 허용치는 `--max-shift`에 지정한 값, 수치 간격에 `--round-up`을 쓴 경우에는 간격에서 1ms를 뺀 값, 그 외에는 `null`입니다. `sampling_mode`는 `fixed_exact`, `fixed_round_up`, `auto_exact`, `auto_bounded` 중 하나입니다.
- `series_count`, `sample_count`, `shifted_sample_count`, `checkpoint_count`, `expanded_slots`는 시계열, 표본, 이동한 표본, 기대 동작 검사, 빈 칸을 펼친 전체 슬롯 수입니다. 선택자가 겹쳐 같은 표본을 여러 번 받아도 `sample_count`에는 한 번만 셉니다.
- 설정 파일 없이 `record`를 실행하면 `recording.source`에 입력 종류(`kind`)와 캡처 구간 선택 방식(`window`)이 기록됩니다. 저장한 응답은 입력 수(`matrix_count`), 서버 조회는 선택자 지정 방식(`selector_mode`)과 개수(`selector_count`)를 남깁니다.
- `record`의 `recording.alerts`에는 경보 이름과 발화 상태였던 평가 시점 수(`firing_checkpoints`)가 담깁니다. `first_firing_offset_ms`와 `last_firing_offset_ms`는 처음과 마지막으로 발화 상태였던 시각을 캡처 시작부터 밀리초로 표시합니다. 한 번도 발화하지 않은 경보는 두 값이 모두 `null`입니다.

## 실제 변경에 적용하기

최근에 고친 알람 하나로 시작하세요. 기존 룰에서는 기대 동작 검사가 실패하고 수정한 룰에서는 통과하는지 확인한 뒤, 생성된 테스트를 룰 변경 PR에 넣어보세요. CI에서는 `promtool test rules incident.test.yml`을 실행하면 됩니다. 테스트와 번들에는 캡처한 메트릭 값과 라벨, 알람 주석이 들어 있으므로 커밋 전에 저장소 접근 범위에 맞는 데이터인지 확인하세요. [Prometheus 룰 테스트 문서](https://prometheus.io/docs/prometheus/latest/configuration/unit_testing_rules/)

## License

Incident to Promtool is available under the [MIT License](LICENSE).
