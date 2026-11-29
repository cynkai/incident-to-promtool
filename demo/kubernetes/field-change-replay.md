## Prometheus alert firing timeline

<code>PaymentErrorsHigh</code> in <code>payment.test.yml</code>.

Verified fixture SHA-256 `4139252b6f18d061c6bf8e12810ef5a5e53474d4b3e716bcf4ccc268f68600cc` against <code>capture.json</code>.

Observed every 30s from 0s through 600s, relative to each test group start.

| Group | Before first observed firing | After first observed firing | Shift | Before firing intervals | After firing intervals |
| ---: | --- | --- | --- | --- | --- |
| 1 | 330s | — | — | 330s–600s | — |

Timing gate `fire-by 420s` **Failed**. Measured from 0s through 600s.

| Group | Candidate first firing | Gate result |
| ---: | --- | --- |
| 1 | — | No candidate firing through end |
