# Incident to Promtool

**Turn a past incident into a native `promtool` test.** Replay a trusted Prometheus rule to generate the expected alerts at every evaluation. Check a proposed change against the same samples, or test which Alertmanager receivers would get the page.

[Quickstart](#quickstart) · [Examples](#examples) · [Check pull requests](#check-pull-requests) · [Documentation](#documentation) · [한국어 사용 가이드](docs/ko/README.md)

[![Four handpicked checkpoints pass. Recording all six evaluations catches a change in the firing pod at minutes two and three.](demo/record/timeline.svg)](demo/record/review.md)

## Install

Use Python 3.10+ and put `promtool` 3.9+ on your `PATH`. [Get promtool](https://github.com/prometheus/prometheus/releases/tag/v3.11.0) from the official Prometheus release.

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install 'incident-to-promtool @ https://github.com/cynkai/incident-to-promtool/archive/refs/tags/v0.25.0.zip'
```

## Quickstart

The package includes an example with a saved [Prometheus response](demo/record/incident.matrix.json), the [current rule](demo/record/before.rules.yml) and a [proposed rule](demo/record/after.rules.yml). Save it to a new directory and record a test.

```sh
incident-to-promtool demo --record --output-dir recorded
cd recorded
incident-to-promtool record --matrix incident.matrix.json --rule-file before.rules.yml \
  --alertname QueueBacklog --output second.test.yml --summary-format json > second.json
```

`record` writes the expected alerts at every evaluation and checks the file with `promtool` before saving it. The [generated test](demo/record/queue.test.yml) also runs with `promtool test rules` alone.

Now check the proposed rule against the same samples.

```sh
incident-to-promtool compare second.test.yml --capture-summary second.json \
  --before before.rules.yml --after after.rules.yml
```

The current rule matches **6/6** evaluations. The proposed rule fires for a different pod at **2m** and **3m**, so it matches **4/6** and `compare` exits **1**. [Read the report](demo/record/review.md)

To use your own incident, [record it from saved samples or a live Prometheus server](docs/record.md#record-directly-from-prometheus).

## Share it in one ZIP

`--bundle` keeps the test, the exact rules and the samples together. A teammate can replay it offline with the CLI and `promtool`.

```sh
incident-to-promtool record --matrix incident.matrix.json --rule-file before.rules.yml \
  --alertname QueueBacklog --bundle my-incident.zip
incident-to-promtool redact-bundle my-incident.zip --label pod --output shared.zip
incident-to-promtool compare-bundle shared.zip --after after.rules.yml
```

`redact-bundle` replaces the pod names with aliases, and the comparison still finds the same two changes. Samples, timestamps and other labels stay as they are, so review the ZIP before sharing it. [What masking covers](docs/record.md#mask-labels-before-sharing)

## Examples

| What are you changing? | Read a sample report | Run the replay |
| --- | --- | --- |
| A Prometheus alert rule | [See which rule meets the seven-minute deadline](demo/payment-rule-review.md) | [Run the payment rule demo](docs/alert-rules.md#check-a-firing-deadline) |
| An alert name | [See why two quiet checkpoints pass after a rename](demo/missing_rule/review.md) | [Check alert rule coverage](docs/alert-rules.md#catch-a-renamed-alert) |
| A per-pod alert threshold | [See three pods firing between passing checkpoints](demo/fanout/review.md) | [Limit simultaneous alerts](docs/alert-rules.md#limit-simultaneous-alerts) |
| A `topk` expression | [See one alert rotate across three pods](demo/churn/review.md) | [Count distinct alert instances](docs/alert-rules.md#count-distinct-alert-instances) |
| An alert’s `for` duration | [See a false alarm despite 3/3 passing checkpoints](demo/quiet/review.md) | [Check the quiet period](docs/alert-rules.md#catch-a-false-alarm-between-checkpoints) |
| An alert shared by several regions | [See how one region hides a late page in another](demo/region/review.md) | [Check alert timing by region](docs/alert-rules.md#check-alert-timing-by-region) |
| An alert built on OpenTelemetry metrics | [See the firing alert point to the wrong cluster](demo/otel/review.md) | [Replay the CPU alert](docs/alert-rules.md#replay-an-opentelemetry-cpu-alert) |
| An alert that reads a recording rule | [See why the queue alert fires one minute late](demo/group_order/review.md) | [Replay rule group order](docs/alert-rules.md#replay-rule-group-order) |
| An Alertmanager route | [See which change drops the on-call page](demo/payment-routing-review.md) | [Run the routing demo](docs/routing.md#try-the-alertmanager-routing-demo) or import a [saved Alertmanager webhook](docs/routing.md#verify-the-receiver-on-a-saved-webhook), [live alert snapshot](docs/routing.md#capture-alerts-from-a-running-alertmanager) or [Grafana webhook](docs/routing.md#replay-a-grafana-webhook) |

## Check pull requests

Commit a generated test and add the Action to a `pull_request` workflow. It replays the test with the rules from before and after the change and fails when the new rules miss a checkpoint. On Linux x64 it installs `promtool` for you.

```yaml
steps:
  - uses: actions/checkout@v6
    with:
      fetch-depth: 0
      persist-credentials: false
  - uses: cynkai/incident-to-promtool@v0.25.0
    with:
      fixture: tests/fixtures/payment.test.yml
      rule-files: |
        prometheus/payment.rules.yml
```

[Timing limits, coverage and ZIP checks in CI](docs/ci.md) · [Receiver checks for Alertmanager](docs/routing.md#run-the-receiver-check-on-pull-requests)

## Documentation

- [Record an incident as a test](docs/record.md): saved samples, a live server, ZIPs and masking
- [Check alert rules](docs/alert-rules.md): deadlines, renamed alerts, false alarms, per-pod and per-region alerts
- [Test Alertmanager routes](docs/routing.md): receivers, webhooks and JUnit results
- [Check rendered Kubernetes rules](docs/kubernetes.md): `PrometheusRule` from Helm or Kustomize
- [Check pull requests](docs/ci.md): the GitHub Action and bundle checks
- [한국어 사용 가이드](docs/ko/README.md): more detail on capture, timing policies, bundles and the Action's inputs

## License

Incident to Promtool is available under the [MIT License](LICENSE).
