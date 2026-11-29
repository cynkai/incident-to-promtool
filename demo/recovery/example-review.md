## Prometheus alert comparison

Verified SHA-256 against capture summaries for 3 fixture(s).

Gate `strict`: **Passed**

| Rule version | Result | Checkpoints matched |
| --- | --- | ---: |
| Before | Passed | 9/9 |
| After | Passed | 9/9 |

| Incident fixture | Before | After |
| --- | --- | --- |
| <code>queue.test.yml</code> | Passed (3/3) | Passed (3/3) |
| <code>recovery.test.yml</code> | Passed (3/3) | Passed (3/3) |
| <code>spike.test.yml</code> | Passed (3/3) | Passed (3/3) |

## Alert firing delay policy

**Passed** (2/2 checks) for <code>sweep.policy.json</code>.

Policy SHA-256 `316bcd9ecc7b7c88de1a473d83d381f4c4dab8e3118cdbfc220554c505e2a8ad`.

### Prometheus alert firing timeline

<code>PaymentQueueBacklog</code> in <code>queue.test.yml</code>.

Verified fixture SHA-256 `580ae3f388d890441674ef4b43bdf0b5bf138228cedf7bd20f5d0cf9cc2197b7` against <code>capture.json</code>.

Observed every 60s from 0s through 720s, relative to each test group start.

| Group | Before first observed firing | After first observed firing | Shift | Before firing intervals | After firing intervals |
| ---: | --- | --- | --- | --- | --- |
| 1 | 120s | 120s | 0s | 120s, 300s–360s | 120s–420s |

Timing gate `fire-by 120s` **Passed**. Measured from 0s through 720s.

| Group | Candidate first firing | Gate result |
| ---: | --- | --- |
| 1 | 120s | Fired by deadline |

Timing gate `resolve-by 540s` **Passed**. Measured from 0s through 720s.

Final resolution is the first quiet evaluation after the last observed firing.

| Group | Baseline last firing | Baseline final resolution | Candidate last firing | Candidate final resolution |
| ---: | --- | --- | --- | --- |
| 1 | 360s | 420s | 420s | Resolved at 480s (Passed) |

Timing gate `max-refires 0` **Passed**. Measured from 0s through 720s.

A refire starts when the alert fires again after a quiet evaluation. The gate checks groups with an expected firing checkpoint.

| Group | Baseline refires | Candidate refires | Gate result |
| ---: | --- | --- | --- |
| 1 | 1 | 0 | Passed |

### Prometheus alert firing timeline

<code>PaymentQueueBacklog</code> in <code>recovery.test.yml</code>.

Verified fixture SHA-256 `bbb3a7cf02fd9378555396b2c200c4663d3a719aab9db1122e35b91e036a1753` against <code>recovery.capture.json</code>.

Observed every 60s from 0s through 360s, relative to each test group start.

| Group | Before first observed firing | After first observed firing | Shift | Before firing intervals | After firing intervals |
| ---: | --- | --- | --- | --- | --- |
| 1 | 120s | 120s | 0s | 120s | 120s–180s |

Timing gate `fire-by 120s` **Passed**. Measured from 0s through 360s.

| Group | Candidate first firing | Gate result |
| ---: | --- | --- |
| 1 | 120s | Fired by deadline |

Timing gate `resolve-by 240s` **Passed**. Measured from 0s through 360s.

Final resolution is the first quiet evaluation after the last observed firing.

| Group | Baseline last firing | Baseline final resolution | Candidate last firing | Candidate final resolution |
| ---: | --- | --- | --- | --- |
| 1 | 120s | 180s | 180s | Resolved at 240s (Passed) |

Timing gate `max-refires 0` **Passed**. Measured from 0s through 360s.

A refire starts when the alert fires again after a quiet evaluation. The gate checks groups with an expected firing checkpoint.

| Group | Baseline refires | Candidate refires | Gate result |
| ---: | --- | --- | --- |
| 1 | 0 | 0 | Passed |
