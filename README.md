# Mask pod names and reproduce a Prometheus alert regression

This training set includes both the original synthetic data and the [masked recording](masked.zip). To send just the masked incident, share `masked.zip` after review. The surrounding example folder contains the original pod names.

![The latest queue depth selects a different pod at the two evaluations skipped by handpicked checks.](timeline.svg)

The [baseline rule](before.rules.yml) selects the worker with the largest two-minute average queue depth. The [candidate](after.rules.yml) uses the latest sample. Both rules fire on time and clear on time. At **2m** and **3m** the candidate selects different workers.

## Verify the recording offline

Extract the example download once and keep [recording.zip](recording.zip) closed. Use Python 3.10+ in a virtual environment with [promtool 3.9 or newer](https://github.com/prometheus/prometheus/releases/tag/v3.11.0) on your PATH.

```sh
python -m pip install 'incident-to-promtool @ https://github.com/cynkai/incident-to-promtool/archive/refs/tags/v0.25.0.zip'
incident-to-promtool verify-bundle recording.zip --replay
incident-to-promtool compare-bundle recording.zip --after after.rules.yml
```

The [verification report](verification.md) confirms the six payload hashes and **6/6** checkpoints. The last command exits **1**. The [comparison report](bundle-review.md) shows which workers changed at 120s and 180s. These reports also come in [verification JSON](verification.json), [comparison JSON](bundle-review.json), [verification JUnit](verification.xml) and [comparison JUnit](bundle-review.xml).

To create a new shareable ZIP from the original inputs, run

```sh
incident-to-promtool record --matrix incident.matrix.json --rule-file before.rules.yml \
  --alertname QueueBacklog --bundle my-incident.zip
incident-to-promtool verify-bundle my-incident.zip --replay
```

The recipient only needs the ZIP, the CLI and promtool. You can also extract a trusted recording into an empty directory and run `promtool test rules incident.test.yml` there.

## Replace pod names before sharing

With the CLI installed, run these commands from this folder.

```sh
incident-to-promtool redact-bundle recording.zip --list-labels
incident-to-promtool redact-bundle recording.zip --label pod --output shared.zip
incident-to-promtool compare-bundle shared.zip --after after.rules.yml
```

The [inventory](labels.json) gives counts without displaying label values. Each of the three pod names gets a different alias. All four firing expectations refer to the same winning pod as before. The CLI checks both versions of the test, writes a fresh ZIP and prints its SHA-256. Add `--format json` to get the [receipt](redaction.json).

| Check | Original | Masked |
| --- | --- | --- |
| Baseline against its recorded expectations | [6/6](verification.md) | [6/6](masked-verification.md) |
| Latest depth against the same expectations | [4/6](bundle-review.md) | [4/6](masked-review.md) |

The comparison exits **1**. It catches exactly the same changes at minutes 2 and 3. To reproduce these results from the prebuilt [masked ZIP](masked.zip), run

```sh
incident-to-promtool verify-bundle masked.zip --replay
incident-to-promtool compare-bundle masked.zip --after after.rules.yml
```

Get machine-readable results for [verification](masked-verification.json) and [comparison](masked-review.json), or inspect [verification JUnit](masked-verification.xml) and [comparison JUnit](masked-review.xml).

Repeat `--label` to mask multiple keys. The CLI refuses to publish a bundle if a selected value appears in unchanged rule text or if either replay fails. For example, the service value also appears in the rule group name, so selecting `service` here stops before writing a ZIP.

Aliases are deterministic. Check full rules, numeric samples, timestamps, remaining labels, URLs and free text for encoded or derived identifiers before sharing a real recording.

## Run the tests with just promtool

Extract this folder and run the three commands with [promtool 3.9 or newer](https://github.com/prometheus/prometheus/releases/tag/v3.11.0) on your PATH. The last command **should fail** with two mismatches.

```sh
promtool test rules handpicked.test.yml
promtool test rules queue.test.yml
promtool test rules candidate.test.yml
```

| File | Rule | Checks matched | Exit |
| --- | --- | ---: | ---: |
| [handpicked.test.yml](handpicked.test.yml) | Latest depth | 4/4 | 0 |
| [queue.test.yml](queue.test.yml) | Two-minute average | 6/6 | 0 |
| [candidate.test.yml](candidate.test.yml) | Latest depth | 4/6 | 1 |

Only the rule path differs between the two six-check files. [Read the report](review.md) to see which pods fired. The same results are available as [JSON](review.json) and [JUnit XML](review.xml).

## Generate the test using only two inputs

Use the CLI installed above and choose a fresh output name each time.

```sh
incident-to-promtool record --matrix incident.matrix.json --rule-file before.rules.yml \
  --alertname QueueBacklog --output rebuilt.test.yml --summary-format json > rebuilt.json
promtool test rules rebuilt.test.yml
cmp queue.test.yml rebuilt.test.yml
```

The [saved response](incident.matrix.json) defines a five-minute window with 18 samples from three workers. `record` derives the boundaries and the sample grid. It checks every minute, including the first and last evaluations. The first firing is at 60s, the last at 240s. [inferred.json](inferred.json) contains the summary for the prebuilt test. With your own data, set `--evaluation-interval` to the actual interval. Supply both `--start` and `--end` to include additional quiet time or to narrow the window.

To try a pipe, combine [two overlapping responses](chunks/). Their shared samples at 3m count once.

```sh
incident-to-promtool record --matrix - --matrix chunks/last.json --rule-file before.rules.yml \
  --alertname QueueBacklog --output merged.test.yml < chunks/first.json
cmp queue.test.yml merged.test.yml
```

[record.json](record.json) and [capture.json](capture.json) show the equivalent configuration and summary from the packaged demo. Use a config file when you need existing expectations, external labels, an external URL or a specific group evaluation order.

## Compare a change

```sh
incident-to-promtool compare rebuilt.test.yml --capture-summary rebuilt.json \
  --before before.rules.yml --after after.rules.yml
```

This exits **1**. Exchange the two rule paths to see the fix pass.

## Optional live replay on your computer

The [OpenMetrics file](live/queue.openmetrics) contains the same synthetic data. This exercise uses a fresh local Prometheus database. The [configuration](live/prometheus.yml) has no scrape targets. Run the commands from the extracted folder in two terminals using the Prometheus server and promtool from the same release.

In your first terminal, load the data and start a temporary server on the loopback interface. Choose another free port in both commands if needed.

```sh
scratch=$(mktemp -d)
promtool tsdb create-blocks-from openmetrics live/queue.openmetrics "$scratch/data"
prometheus --config.file=live/prometheus.yml --storage.tsdb.path="$scratch/data" \
  --web.listen-address=127.0.0.1:19090
```

In the second terminal, use the same Python environment. The `planner` extra enables automatic selector discovery. The CLI sends selected PromQL expressions and their recording-rule dependencies to the specified server’s query parser. Use `--selector queue` instead of `--auto-selectors` to supply the raw selector yourself without installing the extra.

```sh
python -m pip install 'incident-to-promtool[planner] @ https://github.com/cynkai/incident-to-promtool/archive/refs/tags/v0.25.0.zip'
incident-to-promtool record --prometheus-url http://127.0.0.1:19090 \
  --start 2025-01-01T00:00:00Z --end 2025-01-01T00:05:00Z --evaluation-interval 1m \
  --rule-file before.rules.yml --alertname QueueBacklog --auto-selectors --output live.test.yml
cmp queue.test.yml live.test.yml
```

Stop the server in the first terminal with Ctrl+C. The generated test still runs offline.

```sh
promtool test rules live.test.yml
```

Review the baseline behavior before making it a requirement. The recording includes full rule files, raw samples, labels and rendered annotations. Inspect them before sharing real incident data. Verify the source separately before replaying a ZIP. The manifest checks internal consistency.

[Project](https://github.com/cynkai/incident-to-promtool) · [Release](https://github.com/cynkai/incident-to-promtool/releases/tag/v0.25.0) · [한국어 사용 가이드](https://github.com/cynkai/incident-to-promtool/blob/v0.25.0/README.md#장애-기록으로-promtool-테스트-만들기)
