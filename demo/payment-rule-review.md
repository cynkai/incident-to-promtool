## Prometheus alert comparison

Verified SHA-256 against capture summaries for 1 fixture(s).

Gate `strict`: **Passed**

| Rule version | Result | Checkpoints matched |
| --- | --- | ---: |
| Before | Failed | 1/2 |
| After | Passed | 2/2 |

### Checkpoint changes

| Incident fixture | Group | Alert | Offset | Change |
| --- | ---: | --- | --- | --- |
| <code>payment.test.yml</code> | 1 | <code>PaymentErrorsHigh</code> | 420s | Fixed |

### Before mismatches

```text
    alertname: PaymentErrorsHigh, time: 7m, 
        exp:[
            0:
              Labels:{alertname="PaymentErrorsHigh", severity="page"}
              Annotations:{summary="Payment service is returning HTTP 500 responses"}
            ], 
        got:[]
```

## Prometheus alert firing timeline

<code>PaymentErrorsHigh</code> in <code>payment.test.yml</code>.

Verified fixture SHA-256 `dac18b22444181d8ad7b0d5ebe7d970b53eda6c13e8ea4f5dc1d2137015a80a4` against <code>capture.json</code>.

Observed every 30s from 0s through 600s, relative to each test group start.

| Group | Before first observed firing | After first observed firing | Shift | Before firing intervals | After firing intervals |
| ---: | --- | --- | --- | --- | --- |
| 1 | 570s | 330s | 240s earlier | 570s–600s | 330s–600s |

Timing gate `fire-by 420s` **Passed**. Measured from 0s through 600s.

| Group | Candidate first firing | Gate result |
| ---: | --- | --- |
| 1 | 330s | Fired by deadline |
