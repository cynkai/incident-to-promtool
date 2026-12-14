# Would your tests catch a renamed alert?

Start with [review.md](review.md). Both quiet checks match because no `QueueBacklog` alert fires. The new name, `CheckoutQueueBacklog`, has no tests. [restored.md](restored.md) shows what happens when we restore the original name and add a sustained backlog.

| Incident | Inputs | Expected behavior |
| --- | --- | --- |
| Short spike | [queue.test.yml](queue.test.yml) | Stay quiet through minute 4. |
| Spike and sustained backlog | [sustained.test.yml](sustained.test.yml) | Stay quiet through minute 4 and fire by minute 7. |

## Replay both comparisons

From the extracted directory, use Python 3.10+ in a virtual environment with `promtool` on your PATH. The replays run locally with the sample data in this folder.

```sh
python -m pip install 'incident-to-promtool[review] @ https://github.com/cynkai/incident-to-promtool/archive/refs/tags/v0.19.0.zip'
```

Run the rename check first. Exit code **1** confirms the two coverage findings shown in `review.md`.

```sh
incident-to-promtool compare queue.test.yml --before before.rules.yml --after after.rules.yml \
  --capture-summary capture.json --timeline-alertname QueueBacklog --timeline-end 4m \
  --timeline-quiet-through 4m --alert-coverage all
```

Now swap the rules to restore the name. Exit code **0** confirms all five checkpoints and the timing checks in `restored.md`.

```sh
incident-to-promtool compare queue.test.yml sustained.test.yml \
  --capture-summary capture.json --capture-summary sustained.capture.json \
  --before after.rules.yml --after before.rules.yml --alert-coverage positive \
  --timeline-fixture sustained.test.yml --timeline-alertname QueueBacklog \
  --timeline-end 8m --timeline-quiet-through 4m --timeline-fire-by 7m
```

The JSON and JUnit XML versions are provided alongside each Markdown report. Run `sha256sum -c SHA256SUMS` on Linux to check the 16 files against the [GitHub Actions replay](https://github.com/cynkai/incident-to-promtool/actions/runs/49252075171) from [the v0.19.0 code](https://github.com/cynkai/incident-to-promtool/tree/d7dd9f5328156178c6d2cb52a7425be67bcb8f55).

[Project and installation guide](https://github.com/cynkai/incident-to-promtool/blob/v0.19.0/README.md#catch-a-renamed-alert) · [MIT license](LICENSE)
