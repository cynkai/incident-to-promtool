# Record an incident as a test

Record the expected alerts from saved samples or a live Prometheus server, then share the result in one ZIP.

- [Generate a regression test](#generate-a-regression-test)
- [Install the CLI from GitHub](#install-the-cli-from-github)
- [Share a replay in one ZIP](#share-a-replay-in-one-zip)
- [Mask labels before sharing](#mask-labels-before-sharing)
- [Record directly from Prometheus](#record-directly-from-prometheus)
- [Record your own incident](#record-your-own-incident)

## Generate a regression test

A saved [Prometheus response](../demo/record/incident.matrix.json) and a [trusted rule](../demo/record/before.rules.yml) are enough to generate a test. [Install the CLI](#install-the-cli-from-github), then run this inside the extracted [example ZIP](https://github.com/cynkai/incident-to-promtool/archive/refs/tags/demo-record-v0.25.0.zip) or in `demo/record/` from a clone.

```sh
incident-to-promtool record --matrix incident.matrix.json --rule-file before.rules.yml \
  --alertname QueueBacklog --output second.test.yml --summary-format json > second.json
```

`record` finds the first and last samples, records the expected alerts at every evaluation and checks the result with `promtool` before saving it. The generated file matches [queue.test.yml](../demo/record/queue.test.yml) byte for byte. To try the prebuilt test with just `promtool` 3.9+, run `promtool test rules queue.test.yml`.

```sh
incident-to-promtool compare second.test.yml --capture-summary second.json \
  --before before.rules.yml --after after.rules.yml
```

The two-minute average matches **6/6** evaluations. Switching to the latest queue depth changes the firing pod at **2m** and **3m**. The candidate matches **4/6** and `compare` exits **1**. [See the chart](../demo/record/timeline.svg) · [Read the report](../demo/record/review.md) · [Why four handpicked checks pass](alert-rules.md#count-distinct-alert-instances)

## Install the CLI from GitHub

Use Python 3.10+ and put `promtool` 3.9+ on your `PATH`. [Get promtool](https://github.com/prometheus/prometheus/releases/tag/v3.11.0) from the official Prometheus release.

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install 'incident-to-promtool @ https://github.com/cynkai/incident-to-promtool/archive/refs/tags/v0.25.0.zip'
```

The package includes the same example. To generate the test and reports offline in a new directory, run these commands. You can also run [the steps above](#generate-a-regression-test) inside `recorded/`.

```sh
incident-to-promtool demo --record --output-dir recorded
cd recorded
promtool test rules queue.test.yml
```

On Linux x64 with Python 3.10+, `bash scripts/demo.sh --record --output-dir recorded` from a clone downloads and verifies a pinned `promtool` if needed. In a fork, choose **Run workflow → record** in [Payment replay demo](https://github.com/cynkai/incident-to-promtool/actions/workflows/payment-demo.yml) and download `payment-queue-record`.

## Share a replay in one ZIP

A native test reads its rules from disk. To preserve the exact rules you tested, use `--bundle` in place of `--output` with any `record` input. Run this from the example folder.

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

## Mask labels before sharing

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

## Record directly from Prometheus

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

## Record your own incident

- Without a config, supply at least one `--rule-file`. Repeat it for additional files. Repeat `--alertname` to select multiple alerts. Each must fire at least once. The [review extra](alert-rules.md#catch-a-renamed-alert) enables `--all-alerts` and `--allow-silent`. The latter accepts quiet alerts after checking that the rules exist.
- Repeat `--matrix` for saved raw responses from `/api/v1/query` with a range selector. Without a config, `--matrix -` reads one JSON response from stdin and can be combined with files.
- The default window includes the earliest and latest samples across all inputs. Provide both `--start` and `--end` with time zones for a single timestamp, a custom window or a live capture.
- Match `--evaluation-interval` to production (default `1m`). The default `--sample-interval auto` preserves sample times and leaves gaps unfilled. Recording includes the first tick and the last tick at or before the end, up to 10,000 checkpoints including existing expectations.
- To keep existing expectations, supply external labels or set [group order](alert-rules.md#replay-rule-group-order), use `record record.json` with a [capture config](../demo/record/record.json). Put the window, intervals and selectors in the file and omit their command-line options. Existing expectations must pass and stay in the test.

In `second.json`, `recording.source` shows how the capture window was chosen. `recording.alerts` gives the number of firing evaluations and the first and last firing offsets per alert. `recording.rule_files` lists the baseline paths and SHA-256 hashes. Review the behavior before accepting it as a requirement. Inspect samples, labels and rendered annotations before sharing.
