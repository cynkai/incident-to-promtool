## Prometheus alert comparison

**Overall result — Failed** (alert timing)

Verified SHA-256 against capture summaries for 1 fixture(s).

Gate `strict`: **Passed**

| Rule version | Result | Checkpoints matched |
| --- | --- | ---: |
| Before | Passed | 2/2 |
| After | Passed | 2/2 |

## Alert firing delay policy

**Failed** (1/2 checks) for <code>timing.policy.json</code>.

Policy SHA-256 `1669e63e6bbfdc6b7bcc066e67411b66beeea83bdb58fa77f186f6e404e19d99`.

### Prometheus alert firing timeline

<code>QueueBacklog{region="west"}</code> in <code>queue.test.yml</code>.

Verified fixture SHA-256 `e20081b5c228fdd1ef3229429827b4d8c6dc5a691382148bb306c6967fbde043` against <code>capture.json</code>.

Observed every 60s from 0s through 300s, relative to each test group start.

| Group | Before first observed firing | After first observed firing | Shift | Before firing intervals | After firing intervals |
| ---: | --- | --- | --- | --- | --- |
| 1 | 60s | 60s | 0s | 60s–300s | 60s–300s |

Timing gate `fire-by 60s` **Passed**. Measured from 0s through 300s.

| Group | Candidate first firing | Gate result |
| ---: | --- | --- |
| 1 | 60s | Fired by deadline |

### Prometheus alert firing timeline

<code>QueueBacklog{region="east"}</code> in <code>queue.test.yml</code>.

Verified fixture SHA-256 `e20081b5c228fdd1ef3229429827b4d8c6dc5a691382148bb306c6967fbde043` against <code>capture.json</code>.

Observed every 60s from 0s through 300s, relative to each test group start.

| Group | Before first observed firing | After first observed firing | Shift | Before firing intervals | After firing intervals |
| ---: | --- | --- | --- | --- | --- |
| 1 | 60s | 180s | 120s later | 60s–180s, 300s | 180s, 300s |

Timing gate `fire-by 60s` **Failed**. Measured from 0s through 300s.

| Group | Candidate first firing | Gate result |
| ---: | --- | --- |
| 1 | 180s | Fired after deadline |
