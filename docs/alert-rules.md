# Check alert rules

Each section replays a small incident that comes with the package and shows one kind of mistake.

- [Check a firing deadline](#check-a-firing-deadline)
- [Catch a renamed alert](#catch-a-renamed-alert)
- [Catch a false alarm between checkpoints](#catch-a-false-alarm-between-checkpoints)
- [Limit simultaneous alerts](#limit-simultaneous-alerts)
- [Count distinct alert instances](#count-distinct-alert-instances)
- [Check alert timing by region](#check-alert-timing-by-region)
- [Replay an OpenTelemetry CPU alert](#replay-an-opentelemetry-cpu-alert)
- [Replay rule group order](#replay-rule-group-order)
- [Try your own alert hold times](#try-your-own-alert-hold-times)
- [Test passing rules on a new incident](#test-passing-rules-on-a-new-incident)
- [See exactly which rule lines change](#see-exactly-which-rule-lines-change)
- [Check the rules before and after a change](#check-the-rules-before-and-after-a-change)
- [Replay a rule that uses Prometheus external labels or URL](#replay-a-rule-that-uses-prometheus-external-labels-or-url)
- [Capture a metric with a UTF-8 name](#capture-a-metric-with-a-utf-8-name)
- [Replay NaN and infinite samples](#replay-nan-and-infinite-samples)
- [Run the demos from a clone](#run-the-demos-from-a-clone)

## Check a firing deadline

```sh
incident-to-promtool demo --output-dir payment-demo
```

The ten-minute replay checks that `PaymentErrorsHigh` is quiet at **1m30s** and firing at **7m**. It also measures first firing against a **7m** deadline. Times are measured from the start of replay.

| Rule | Checkpoints matched | First firing | Deadline |
| --- | ---: | ---: | --- |
| Baseline (`for: 6m`) | 1/2 | 9m30s | Missed |
| Default candidate (`for: 2m`) | 2/2 | 5m30s | Met |

Deploying this alert with Helm or Kustomize? Check that the rendered `PrometheusRule` still has the rule that fired at 5m30s. [Verify a rendered PrometheusRule](kubernetes.md#verify-a-rendered-prometheusrule) · [See the edits that made it miss the deadline](kubernetes.md#explain-a-change-to-an-alert)

Would that alert still reach the payment on-call route? Changing `severity` from `page` to `warning` keeps the same firing time and selects a different Alertmanager receiver. You can also replay routing changes before a merge, for example to retire an audit receiver while keeping every payment page on call. [Protect an on-call receiver](routing.md#protect-an-on-call-receiver) · [View routing results in CI](routing.md#publish-routing-results-as-junit)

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

The command runs the baseline once, reports both candidates, and exits **1** because `late` misses the deadline. Use your own fixtures and rule files in the same command. [Compare multiple rule sets](ko/compare.md#한-장애에서-여러-후보-룰-비교)

To try a hold time in a fork, open **Actions → Payment replay demo → Run workflow** and set `candidate_for`. Select `compare_with_default` to see it beside the default 2m rule in the job summary. The `payment-replay` artifact contains the incident and single-candidate report. The optional `payment-candidates` artifact contains the reference rule and side-by-side results.

To check when an alert clears, run `incident-to-promtool demo --recovery`. Two queue alerts fire on time and pass every checkpoint. One clears at **3m**, while the other stays active past a **4m** deadline. Add `--output-dir queue-replay` to keep the samples, rules, and reports. [Recovery example](ko/timeline.md#경보-해제-기한)

To test alert flapping, run `incident-to-promtool demo --flapping`. Of the three bundled rules, the **2m** `keep_firing_for` setting avoids a second firing and clears by **9m**. [Flapping example](ko/timeline.md#경보-재발화-횟수-제한)

## Catch a renamed alert

A teammate renames `QueueBacklog` to `CheckoutQueueBacklog`, but the tests still use the old name. At **2m**, a spike puts the alert into the pending state for one evaluation. Both quiet checkpoints at **0m** and **4m** pass, along with the quiet check for the whole interval. [Read the coverage report](../demo/missing_rule/review.md)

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

## Catch a false alarm between checkpoints

Removing `for: 2m` from `QueueBacklog` still passes **3/3 checkpoints**. Both rules are quiet at **0m** and **4m** and firing at **7m**. The candidate also fires at **2m** during a brief spike. [Read the replay report](../demo/quiet/review.md)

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

**Which hold time works?** On this trace, `for: 1m` and `for: 2m` ignore the spike and fire at **6m** and **7m** respectively. A three-minute hold misses the deadline by one minute. [Compare all four holds](../demo/quiet/holds.md)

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

## Limit simultaneous alerts

Lowering the `QueueBacklog` threshold from 100 to 10 passes **4/4 checkpoints**. Both rules fire at **1m**, clear at **5m** and never refire. At **3m** the candidate fires on **three pods** while the baseline fires on one. [Read the report](../demo/fanout/review.md)

![Four checkpoints pass even as the peak rises from one firing pod to three between checks.](../demo/fanout/timeline.svg)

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

## Count distinct alert instances

What if only one pod fires at a time, but the pod keeps changing? Both rules pass **4/4 checkpoints** and peak at one firing instance. The candidate reaches **three distinct instances** during the incident. [Read the report](../demo/churn/review.md)

The baseline uses `topk` to select the pod with the highest two-minute average queue depth in each service. It picks `worker-1` from **1m** through **4m**. Switching to the latest queue depth selects `worker-1 → worker-2 → worker-3 → worker-1`.

![The distinct count rises to two at minute two and three at minute three. Returning to worker-1 leaves it at three.](../demo/churn/timeline.svg)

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

## Check alert timing by region

Raising the queue threshold from 10 to 50 passes both checkpoints at **0m** and **3m**. A deadline on `QueueBacklog` alone also passes because west fires at **1m** under both rules. East moves from **1m** to **3m**. The demo exits **0** when it reproduces that missed deadline. [Regional timing report](../demo/region/review.md)

```sh
incident-to-promtool demo --region --output-dir region-demo
cd region-demo
incident-to-promtool timeline queue.test.yml --before before.rules.yml --after after.rules.yml \
  --alertname QueueBacklog --match-label region=east --end 5m --fire-by 1m
```

The `timeline` command exits **1**. Omit `--match-label region=east` to see the combined timeline. To enforce both deadlines in CI, run this from the same directory. The policy checks west and east separately and exits **1** for east. [Timing policy](../demo/region/timing.policy.json)

```sh
incident-to-promtool compare queue.test.yml --before before.rules.yml --after after.rules.yml \
  --timeline-policy timing.policy.json
```

For one check, use `--match-label KEY=VALUE` with `timeline`, `--timeline-match-label KEY=VALUE` with comparison commands, or `timeline-match-labels` in the GitHub Action (one pair per line). Repeat the option to require every pair on the same firing alert. Matching uses the final alert labels and permits extra labels. Use each UTF-8 key once and supply an exact, nonempty value. The keys `alertname` and `__name__` are reserved.

Each policy check can specify `"match_labels": {"region": "east"}`. A tick counts as firing if **any** matching instance fires. To give each service in east its own deadline, add a separate check per service with both `region` and `service`. Firing deadlines, recovery deadlines and refire limits require a checkpoint that expects a matching alert in the test group. A delay limit uses groups with a matching baseline firing. Checkpoint comparisons still cover all alert instances.

Label checks read the alert instances reported by `promtool test rules` in JUnit, including labels set by the rule. If the labels cannot be decoded, the command stops with exit **2**. CI exercises this format on promtool 3.9.0 and 3.11.0.

## Replay an OpenTelemetry CPU alert

With the CLI and `promtool` installed, run this offline replay of `system.cpu.utilization`. Both rules fire at **1m** for the `checkout` namespace. The baseline points responders to staging. The candidate reads the production cluster and URL from the Prometheus deployment, so the notification matches the incident.

```sh
incident-to-promtool demo --otel --output-dir otel-demo
```

The directory contains the captured samples, both rules, the generated test and the Markdown, JSON and JUnit reports. [See the annotation change](../demo/otel/review.md) · [Inspect the incident configuration](../demo/otel/demo.json)

## Replay rule group order

The checkout queue depth jumps to 120 at **1m**. A recording rule sums the depth, and an alert fires when its result exceeds 100. Run the bundled incident with `promtool` on your `PATH`.

```sh
incident-to-promtool demo --group-order --output-dir order-demo
```

The incident JSON sets `"group_eval_order": ["paging", "recording"]`. At each evaluation tick, `promtool` runs the alert group first, so the alert sees the previous recording and fires at **2m**. The candidate places the recording rule above the alert in the same group. It fires at **1m** and passes all three checkpoints. [Rule change](../demo/group_order/after.rules.yml) · [Full replay report](../demo/group_order/review.md)

Set `group_eval_order` at the top level of your incident JSON to exercise a particular order in `promtool`. Use the exact rule group names, once each. Only the relative order of listed groups is specified. A listed name absent from the rule files has no effect. The setting controls the test at shared evaluation ticks. Production rule groups are scheduled separately. For a dependency that needs the same tick's value, put the producer before its consumer in one group. [Prometheus rule test configuration](https://github.com/prometheus/prometheus/blob/v3.11.0/docs/configuration/unit_testing_rules.md#L28-L35) · [Recording rule evaluation](https://github.com/prometheus/prometheus/blob/v3.11.0/docs/configuration/recording_rules.md#L43-L50)

To find cross-group references in your own rules, run `plan-capture` with the `planner` extra and a running Prometheus. From a clone, this command lists `checkout:queue_depth:sum` in the JSON field `group_dependencies`, with its producer group `recording` and consumer group `paging`. [Plan a capture from rule files](ko/capture.md#캡처할-시계열-계획)

```sh
incident-to-promtool plan-capture demo/group_order/before.rules.yml --alertname CheckoutQueueBacklog \
  --prometheus-url http://localhost:9090 --show-group-dependencies
```

## Try your own alert hold times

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

The table shows one reason each failing pair was rejected. Open `queue-review/review.md` for the first blocking checkpoint and timing check per pair, followed by the full firing and clearing observations. [Read the passing rule’s report](../demo/recovery/example-review.md) · [See all nine candidates on GitHub](https://github.com/cynkai/incident-to-promtool/actions/runs/46289942140)

Send `queue-review/passing-rules.zip` to a reviewer. With just the CLI, they can use `--explain` to read the recorded checkpoints, first firing, refires and recovery times. For this candidate the two sustained backlogs both triggered at **2m** and cleared at **8m** and **4m**. The brief spike passed all three quiet checkpoints.

To save the tested YAML and its original Markdown and JSON reports together, run the following command. If several candidates passed, use `--list` to see their names and add `--candidate 'NAME'` to select one.

```sh
incident-to-promtool export-candidate queue-review/passing-rules.zip --output-dir selected-rules --include-evidence
```

To run it in a fork, open **Payment replay demo → Run workflow**, select `sweep`, enter `0s 1m 2m` in both duration lists and enable `save_passing`. The job extracts the sole passing rule, replays it against the three fixtures and compares both reports byte for byte with the archived evidence. Download `payment-queue-sweep` for the ZIP, the independent replay and the samples. [Open the replay workflow](https://github.com/cynkai/incident-to-promtool/actions/workflows/payment-demo.yml)

For your own fixtures, use `compare-candidates --vary-alert NAME` with either option or both. Supplying one option leaves the other setting at its baseline value. To try just the retention values on two incidents, omit `--for` from the demo. [Replay your own rule](ko/compare.md#경보-발화와-유지-시간을-함께-비교) · [View a completed retention comparison](https://github.com/cynkai/incident-to-promtool/actions/runs/46283043697)

## Test passing rules on a new incident

Two of nine alert settings pass both sustained backlog incidents. Would either raise a false alarm during a brief spike? The holdout demo sets that third trace aside until the first comparison has finished. Run it locally with the CLI's `sweep` extra installed.

```sh
incident-to-promtool demo --holdout --output-dir queue-holdout
```

| Candidate saved after the first two incidents | State at 1m | State at 2m | State at 3m |
| --- | --- | --- | --- |
| `for=0s, keep_firing_for=1m` | Firing | Firing | Quiet |
| `for=1m, keep_firing_for=1m` | Quiet | Quiet | Quiet |

Open `training.md` and `holdout.md` inside `queue-holdout/` to see both decisions. To replay the second comparison yourself, run this inside that directory. It exits **1** because one of the two candidates fires on the spike. [Compare the two finalists](../demo/recovery/holdout-review.md)

```sh
incident-to-promtool compare-candidates spike.test.yml --capture-summary spike.capture.json \
  --before baseline.rules.yml --from-passing training-passing.zip
```

Use the same command with your own fixtures and current baseline. It reads the tested rule bytes directly from the ZIP and evaluates the baseline once. To narrow the comparison, repeat `--select-candidate 'NAME'` for the names you want. [Archive replay options](ko/compare.md#통과한-후보를-새-장애에서-재검사)

To review the winner before adopting the rule, open `winner-review.md`. It shows the same rule passing **6/6 backlog checkpoints** with firing and recovery limits, then **3/3 quiet checkpoints** on the spike. A reviewer with just the two evidence ZIPs and the CLI can reproduce it offline.

```sh
incident-to-promtool export-candidate holdout-passing.zip --explain --also-passed training-passing.zip
```

Add `--format json` for the full comparison from each run. The CLI verifies the selected candidate's rule files in order and checks both archived reports against their SHA-256 digests. It also flags fixture bytes reused across stages and reports when a fixture digest was unavailable. To inspect the tested YAML, run `incident-to-promtool export-candidate holdout-passing.zip --output-dir selected-rules`. [See the generated review](../demo/recovery/winner-review.md)

To run it in a fork, select `holdout` in **Payment replay demo → Run workflow**. Download `payment-queue-holdout` for both comparisons, the incident inputs and the winning rule. [Open the replay workflow](https://github.com/cynkai/incident-to-promtool/actions/workflows/payment-demo.yml)

## See exactly which rule lines change

In the payment queue example, the winner keeps the baseline's `for: 1m` and adds `keep_firing_for: 1m`. The saved patch also shows indentation changes from the generated YAML. From inside `queue-holdout/`, reproduce it with the final ZIP and the CLI alone. [View the patch](../demo/recovery/winner.patch)

```sh
incident-to-promtool export-candidate holdout-passing.zip --diff
```

For your own comparisons, add `--include-baseline` to `compare-candidates --export-passing FILE.zip` to save the exact native rule files that `promtool` used for the baseline. To compare the candidate with a local rule instead, run `incident-to-promtool export-candidate FILE.zip --diff --against current.rules.yml`. This also works with older archives. Repeat `--against` in replay order for multiple native files. An empty patch means the compared files match byte for byte.

## Check the rules before and after a change

Before applying a reviewed patch, check that the local rule files still match the baseline used in the replay. After the change, use `--expect candidate` on the updated files. To try both checks on the payment queue example, run these commands inside `queue-holdout/`.

```sh
incident-to-promtool export-candidate holdout-passing.zip --check-current --against baseline.rules.yml --expect baseline
incident-to-promtool export-candidate holdout-passing.zip --output-dir winning-rules
incident-to-promtool export-candidate holdout-passing.zip --check-current --against winning-rules/rules-1.yml --expect candidate
```

The check reads the local files and verifies the rule payloads in the ZIP. For native Prometheus files it compares exact bytes, including comments and line endings. With multiple files, repeat `--against` in replay order. The report identifies each file by its position, path and digest. [Check rendered Kubernetes manifests](kubernetes.md#verify-a-rendered-prometheusrule)

| Reported state | What the supplied files match |
| --- | --- |
| `baseline` | The complete tested baseline |
| `candidate` | The complete passing candidate |
| `unchanged` | Both complete versions, which have identical rule bytes |
| `partial` | A mixture of baseline and candidate files |
| `drifted` | At least one position matches neither recorded version |

By default either complete version passes. The CLI exits **0** for the expected state, **1** for a mismatch with a report, and **2** for an input error such as an unreadable file or an archive without a baseline. Use `--format json` for full SHA-256 digests. [See the report after a one-line edit](../demo/recovery/current-rules-drift.md)

In a GitHub Actions job with Bash and Python 3.10+, check out the rules and make the reviewed ZIP available, then add this step. It fails the job if the supplied file differs from the tested candidate and shows which file differed in the job summary.

```yaml
- name: Verify reviewed payment rule
  uses: cynkai/incident-to-promtool/check-current@v0.25.0
  with:
    archive: review/holdout-passing.zip
    rules: rules/payment-queue.yml
    expect: candidate
```

For multiple files use a YAML block scalar for `rules`, one path per line. If the archive contains multiple passing candidates, supply `candidate` with the exact name. The step publishes `status`, `passed` and `report-path` on both matches and mismatches. [Action inputs and outputs](../check-current/action.yml)

## Replay a rule that uses Prometheus external labels or URL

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

At a firing checkpoint, expect `source_cluster` to be `prod-eu` and `source` to be `https://prom.example.invalid/monitoring/alerts`. The external fields supply template values to `promtool`. Input series keep their captured labels, and the expected alerts describe the labels and annotations the rule actually emits. If Alertmanager's delivered alert also has a delivery-only `cluster` label, use `"drop_labels": ["cluster"]` on the webhook expectation and keep the rule's `source_cluster` label. [Webhook-derived expectations](ko/capture.md#alertmanager-웹훅으로-기대-동작-만들기)

## Capture a metric with a UTF-8 name

Use the metric and label names your Prometheus stores. For example, the OpenTelemetry payment capture uses the selector `{__name__="system.cpu.utilization","k8s.namespace.name"="checkout","cpu.mode"="user"}`. The planner can derive the selector from a rule, and the generated fixture keeps the original names. [Plan a capture from rules](ko/capture.md#캡처할-시계열-계획) · [Sample incident config](../demo/otel/demo.json)

Check coverage by passing the metric name itself. From the repository root, this example checks the bundled samples offline.

```sh
incident-to-promtool inspect demo/otel/demo.json --matrix demo/otel/incident.matrix.json \
  --require-metric system.cpu.utilization --format json
```

For a metric name with spaces or a leading digit, pass a JSON string as a single shell argument, for example `--require-metric '"9 requests"'`. Both forms match the exact `__name__` value.

## Replay NaN and infinite samples

Prometheus can return `"NaN"` for a ratio such as `0 / 0`. Captures require finite sample values by default. To preserve these observations, add `"allow_nonfinite_samples": true` at the top level of the incident JSON. This also accepts the exact strings `"+Inf"` and `"-Inf"`. The fixture and bundle retain those values for offline replay.

```sh
incident-to-promtool inspect incident.json --matrix incident.matrix.json \
  --require-metric ratio --max-gap 1m --format json
```

When the capture includes these values, `nonfinite_samples` in the JSON summary counts each kind, for example `{"NaN": 1, "+Inf": 2, "-Inf": 0}`. The `inspect` report also shows the counts for affected series. Overlapping inputs count once per series and timestamp. These samples count as present for metric coverage and gap checks. A missing sample leaves a gap. Prometheus range queries omit internal staleness markers, so their timing cannot be recovered from this input.

## Run the demos from a clone

On Linux x64 the Bash demo downloads and verifies a pinned `promtool` when needed. Set `PROMTOOL=/path/to/promtool` to use a specific executable.

```sh
git clone --branch v0.25.0 https://github.com/cynkai/incident-to-promtool.git
cd incident-to-promtool
bash scripts/demo.sh
```

Run `bash scripts/demo.sh --timing` for the same offline payment replay with a seven-minute firing deadline. [Payment timing demo](ko/payment-demo.md#발화-기한-예제)

Run `bash scripts/demo.sh --recovery` for the payment queue recovery example. It succeeds when it reproduces the expected difference between the two rules. [Alert recovery example](ko/timeline.md#경보-해제-기한)

Run `bash scripts/demo.sh --coverage` to replay two bundles. The proposed rule passes all four alert checkpoints. In `sparse.zip`, the samples at 00:00:30 and 00:01:30 UTC on 2025-01-01 are 60 seconds apart, exceeding the 45-second limit. The demo succeeds when it reproduces that failure. Add `--output-dir ./coverage-example` to keep the inputs and reports for offline replay. [Bundle coverage demo](ko/payment-demo.md#번들-표본-검사-예제)
