## Prometheus alert comparison

Verified SHA-256 against capture summaries for 2 fixture(s).

Gate `strict`: **Passed**

| Rule version | Result | Checkpoints matched |
| --- | --- | ---: |
| Before | Failed | 4/5 |
| After | Passed | 5/5 |

| Incident fixture | Before | After |
| --- | --- | --- |
| <code>queue.test.yml</code> | Passed (2/2) | Passed (2/2) |
| <code>sustained.test.yml</code> | Failed (2/3) | Passed (3/3) |

### Checkpoint changes

| Incident fixture | Group | Alert | Offset | Change |
| --- | ---: | --- | --- | --- |
| <code>sustained.test.yml</code> | 1 | <code>QueueBacklog</code> | 420s | Fixed |

### Before mismatches

#### <code>sustained.test.yml</code>

```text
    alertname: QueueBacklog, time: 7m, 
        exp:[
            0:
              Labels:{alertname="QueueBacklog", service="checkout"}
              Annotations:{}
            ], 
        got:[]
```

## Alert rule coverage

Mode `positive` **Passed** (1/1 alert names covered).

| Alert | Candidate rules | Checkpoints | Positive checkpoints | Result | Incident fixtures |
| --- | ---: | ---: | ---: | --- | --- |
| <code>QueueBacklog</code> | 1 | 5 | 1 | Covered | <code>queue.test.yml</code>, <code>sustained.test.yml</code> |

## Prometheus alert firing timeline

<code>QueueBacklog</code> in <code>sustained.test.yml</code>.

Verified fixture SHA-256 `686f49df60343ab652e0fcea60fad81a1d2146a80f0651b560205478ae825907` against <code>sustained.capture.json</code>.

Observed every 60s from 0s through 480s, relative to each test group start.

| Group | Before first observed firing | After first observed firing | Shift | Before firing intervals | After firing intervals |
| ---: | --- | --- | --- | --- | --- |
| 1 | — | 420s | — | — | 420s–480s |

Timing gate `fire-by 420s` **Passed**. Measured from 0s through 480s.

| Group | Candidate first firing | Gate result |
| ---: | --- | --- |
| 1 | 420s | Fired by deadline |

Timing gate `quiet-through 240s` **Passed**. Measured from 0s through 240s.

| Group | Before | After | Gate result |
| ---: | --- | --- | --- |
| 1 | Stayed quiet | Stayed quiet | Passed |
