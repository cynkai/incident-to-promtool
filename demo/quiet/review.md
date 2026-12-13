## Prometheus alert comparison

**Overall result — Failed** (alert timing)

Verified SHA-256 against capture summaries for 1 fixture(s).

Gate `strict`: **Passed**

| Rule version | Result | Checkpoints matched |
| --- | --- | ---: |
| Before | Passed | 3/3 |
| After | Passed | 3/3 |

## Prometheus alert firing timeline

<code>QueueBacklog</code> in <code>queue.test.yml</code>.

Verified fixture SHA-256 `686f49df60343ab652e0fcea60fad81a1d2146a80f0651b560205478ae825907` against <code>capture.json</code>.

Observed every 60s from 0s through 480s, relative to each test group start.

| Group | Before first observed firing | After first observed firing | Shift | Before firing intervals | After firing intervals |
| ---: | --- | --- | --- | --- | --- |
| 1 | 420s | 120s | 300s earlier | 420s–480s | 120s, 300s–480s |

Timing gate `fire-by 420s` **Passed**. Measured from 0s through 480s.

| Group | Candidate first firing | Gate result |
| ---: | --- | --- |
| 1 | 120s | Fired by deadline |

Timing gate `quiet-through 240s` **Failed**. Measured from 0s through 240s.

| Group | Before | After | Gate result |
| ---: | --- | --- | --- |
| 1 | Stayed quiet | First fired at 120s (1 firing tick) | Unexpected firing |
