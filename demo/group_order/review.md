## Prometheus alert comparison

Verified SHA-256 against capture summaries for 1 fixture(s).

Gate `strict`: **Passed**

| Rule version | Result | Checkpoints matched |
| --- | --- | ---: |
| Before | Failed | 2/3 |
| After | Passed | 3/3 |

### Checkpoint changes

| Incident fixture | Group | Alert | Offset | Change |
| --- | ---: | --- | --- | --- |
| <code>queue.test.yml</code> | 1 | <code>CheckoutQueueBacklog</code> | 60s | Fixed |

### Before mismatches

```text
    alertname: CheckoutQueueBacklog, time: 1m, 
        exp:[
            0:
              Labels:{alertname="CheckoutQueueBacklog", severity="page"}
              Annotations:{}
            ], 
        got:[]
```

## Prometheus alert firing timeline

<code>CheckoutQueueBacklog</code> in <code>queue.test.yml</code>.

Verified fixture SHA-256 `6da11ddcd76bafd580834853ec795b1ecf43a03570964fc91b794332934131f6` against <code>capture.json</code>.

Observed every 60s from 0s through 180s, relative to each test group start.

| Group | Before first observed firing | After first observed firing | Shift | Before firing intervals | After firing intervals |
| ---: | --- | --- | --- | --- | --- |
| 1 | 120s | 60s | 60s earlier | 120s–180s | 60s–180s |

Timing gate `fire-by 60s` **Passed**. Measured from 0s through 180s.

| Group | Candidate first firing | Gate result |
| ---: | --- | --- |
| 1 | 60s | Fired by deadline |
