# One active alert, three different pods

![The candidate rotates from worker-1 to worker-2 and worker-3 before returning to worker-1.](timeline.svg)

Open [review.md](review.md) to see why the candidate fails. Then open [restored.md](restored.md) to see the original rule pass on the same synthetic queue samples. Each report is also available in JSON and JUnit XML.

| Rule | Checkpoints | Peak firing | Distinct firing | Varying labels |
| --- | ---: | ---: | ---: | --- |
| [Rank by the two-minute average](before.rules.yml) | 4/4 | 1 | 1 | None |
| [Rank by the latest sample](after.rules.yml) | 4/4 | 1 | 3 | `pod` |

## Run both checks locally

Use the extracted directory, Python 3.10+ in a virtual environment and `promtool` on your PATH. After installing the CLI, both replays run offline.

```sh
python -m pip install 'incident-to-promtool @ https://github.com/cynkai/incident-to-promtool/archive/refs/tags/v0.21.0.zip'
```

Reproduce the change with the two limits enabled. Exit code **1** indicates the expected failure at minute two. Remove `--timeline-max-distinct-instances 1` to see the peak check pass on its own.

```sh
incident-to-promtool compare queue.test.yml --before before.rules.yml --after after.rules.yml \
  --capture-summary capture.json --timeline-alertname QueueBacklog --timeline-end 5m \
  --timeline-fire-by 1m --timeline-resolve-by 5m --timeline-max-refires 0 \
  --timeline-max-firing-instances 1 --timeline-max-distinct-instances 1
```

Swap the rules to restore the two-minute average. Expect exit code **0**.

```sh
incident-to-promtool compare queue.test.yml --before after.rules.yml --after before.rules.yml \
  --capture-summary capture.json --timeline-alertname QueueBacklog --timeline-end 5m \
  --timeline-fire-by 1m --timeline-resolve-by 5m --timeline-max-refires 0 \
  --timeline-max-firing-instances 1 --timeline-max-distinct-instances 1
```

On Linux, run `sha256sum -c SHA256SUMS` to verify the replay files from [the demo run](https://github.com/cynkai/incident-to-promtool/actions/runs/49393883291). This archive contains data and reports for [the v0.21.0 code](https://github.com/cynkai/incident-to-promtool/tree/114de60afb325b6a331f3939fd631ce6af635a9f).

[Project guide](https://github.com/cynkai/incident-to-promtool/blob/v0.21.0/README.md#count-distinct-alert-instances) · [MIT license](LICENSE)
