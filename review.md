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

Verified fixture SHA-256 `919f14eaf0255562e2eb39f712141c1e0c89ac9f076673aaa179c6870322f4e4` against <code>capture.json</code>.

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

Timing gate `max-firing-instances 1` **Passed**. Counted distinct firing label sets at each evaluation from 0s through 300s.

| Group | Before peak | After peak | First over limit | Ticks over limit | Result |
| ---: | --- | --- | --- | ---: | --- |
| 1 | 1 at 60s | 1 at 60s | — | 0 | Passed |

Timing gate `max-distinct-instances 1` **Failed**. Counted each firing label set once per group from 0s through 300s, even if it returned.

| Group | Before distinct | After distinct | First over limit | Varying labels before | Varying labels after | Result |
| ---: | ---: | ---: | --- | --- | --- | --- |
| 1 | 1 | 3 | 2 at 120s | — | <code>pod</code> | Too many distinct instances |
