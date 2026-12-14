# Catch a burst of simultaneous alerts

![Lowering the threshold raises the peak from one to three firing pods, even though all four checkpoints match.](timeline.svg)

Open [review.md](review.md) to inspect the failure, then [fixed.md](fixed.md) for a passing alternative on the same synthetic incident. No installation is needed to read the results. Each report also comes in JSON and JUnit XML.

| Rule | Threshold | Checkpoints | Firing pods at 2m | Firing pods at 3m |
| --- | ---: | ---: | ---: | ---: |
| [Original](before.rules.yml) | 100 | 4/4 | 1 | 1 |
| [Proposed](after.rules.yml) | 10 | 4/4 | 2 | 3 |
| [Alternative](fixed.rules.yml) | 50 | 4/4 | 1 | 1 |

## Replay the checks

Run these commands in the extracted directory. Use Python 3.10+ in a virtual environment with `promtool` on your PATH. Once installed, all comparisons run offline.

```sh
python -m pip install 'incident-to-promtool @ https://github.com/cynkai/incident-to-promtool/archive/refs/tags/v0.20.0.zip'
```

First, reproduce the failed check in `review.md`. The expected exit code is **1**.

```sh
incident-to-promtool compare queue.test.yml --before before.rules.yml --after after.rules.yml \
  --capture-summary capture.json --timeline-alertname QueueBacklog --timeline-end 5m \
  --timeline-fire-by 1m --timeline-resolve-by 5m --timeline-max-refires 0 \
  --timeline-max-firing-instances 1
```

Then check the alternative that passes on this trace. Expect exit code **0** and the results in `fixed.md`.

```sh
incident-to-promtool compare queue.test.yml --before after.rules.yml --after fixed.rules.yml \
  --capture-summary capture.json --timeline-alertname QueueBacklog --timeline-end 5m \
  --timeline-fire-by 1m --timeline-resolve-by 5m --timeline-max-refires 0 \
  --timeline-max-firing-instances 1
```

Use `sha256sum -c SHA256SUMS` on Linux to verify the 13 replay files from [the demo run](https://github.com/cynkai/incident-to-promtool/actions/runs/49389876629). These are sample inputs and results from [the code at v0.20.0](https://github.com/cynkai/incident-to-promtool/tree/3efc3c38dc139308f0c529d32e5d7b9bae12b8ab).

[Full guide](https://github.com/cynkai/incident-to-promtool/blob/v0.20.0/README.md#limit-simultaneous-alerts) · [MIT license](LICENSE)
