## Prometheus alert comparison

**Overall result — Failed** (alert rule coverage)

Verified SHA-256 against capture summaries for 1 fixture(s).

Gate `strict`: **Passed**

| Rule version | Result | Checkpoints matched |
| --- | --- | ---: |
| Before | Passed | 2/2 |
| After | Passed | 2/2 |

## Alert rule coverage

Mode `all` **Failed** (0/2 alert names covered).

| Alert | Candidate rules | Checkpoints | Positive checkpoints | Result | Incident fixtures |
| --- | ---: | ---: | ---: | --- | --- |
| <code>CheckoutQueueBacklog</code> | 1 | 0 | 0 | No checkpoints | — |
| <code>QueueBacklog</code> | 0 | 2 | 0 | Missing alert rule | <code>queue.test.yml</code> |

## Prometheus alert firing timeline

<code>QueueBacklog</code> in <code>queue.test.yml</code>.

Verified fixture SHA-256 `4923bbecb2e7e7993445e1d1e8deb6b5296573327b58ab6202f5265acdc98662` against <code>capture.json</code>.

Observed every 60s from 0s through 240s, relative to each test group start.

| Group | Before first observed firing | After first observed firing | Shift | Before firing intervals | After firing intervals |
| ---: | --- | --- | --- | --- | --- |
| 1 | — | — | — | — | — |

Timing gate `quiet-through 240s` **Passed**. Measured from 0s through 240s.

| Group | Before | After | Gate result |
| ---: | --- | --- | --- |
| 1 | Stayed quiet | Stayed quiet | Passed |
