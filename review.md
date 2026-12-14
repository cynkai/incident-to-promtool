## Prometheus alert comparison

**Overall result — Failed** (alert timing)

Verified SHA-256 against capture summaries for 1 fixture(s).

Gate `strict`: **Passed**

| Rule version | Result | Checkpoints matched |
| --- | --- | ---: |
| Before | Passed | 4/4 |
| After | Passed | 4/4 |

## Prometheus alert firing timeline

<code>QueueBacklog</code> in <code>queue.test.yml</code>.

Verified fixture SHA-256 `0f62ffbe61ea1cdc3d84143d4da18061e932d6d1a87cd2f17bf4963cc94fafec` against <code>capture.json</code>.

Observed every 60s from 0s through 300s, relative to each test group start.

| Group | Before first observed firing | After first observed firing | Shift | Before firing intervals | After firing intervals |
| ---: | --- | --- | --- | --- | --- |
| 1 | 60s | 60s | 0s | 60s–240s | 60s–240s |

Timing gate `fire-by 60s` **Passed**. Measured from 0s through 300s.

| Group | Candidate first firing | Gate result |
| ---: | --- | --- |
| 1 | 60s | Fired by deadline |

Timing gate `resolve-by 300s` **Passed**. Measured from 0s through 300s.

Final resolution is the first quiet evaluation after the last observed firing.

| Group | Baseline last firing | Baseline final resolution | Candidate last firing | Candidate final resolution |
| ---: | --- | --- | --- | --- |
| 1 | 240s | 300s | 240s | Resolved at 300s (Passed) |

Timing gate `max-refires 0` **Passed**. Measured from 0s through 300s.

A refire starts when the alert fires again after a quiet evaluation. The gate checks groups with an expected firing checkpoint.

| Group | Baseline refires | Candidate refires | Gate result |
| ---: | --- | --- | --- |
| 1 | 0 | 0 | Passed |

Timing gate `max-firing-instances 1` **Failed**. Counted distinct firing label sets at each evaluation from 0s through 300s.

| Group | Before peak | After peak | First over limit | Ticks over limit | Result |
| ---: | --- | --- | --- | ---: | --- |
| 1 | 1 at 60s | 3 at 180s | 2 at 120s | 2 | Too many firing instances |
