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
| <code>cpu.test.yml</code> | 1 | <code>CpuUtilizationHigh</code> | 90s | Fixed |

### Before mismatches

```text
    alertname: CpuUtilizationHigh, time: 1m30s, 
        exp:[
            0:
              Labels:{alertname="CpuUtilizationHigh", "k8s.namespace.name"="checkout", severity="page"}
              Annotations:{source="https://prometheus.example.invalid/production/alerts", summary="High CPU in checkout (production)"}
            ], 
        got:[
            0:
              Labels:{alertname="CpuUtilizationHigh", "k8s.namespace.name"="checkout", severity="page"}
              Annotations:{source="https://prometheus.example.invalid/staging/alerts", summary="High CPU in checkout (staging)"}
            ]
```

## Prometheus alert firing timeline

<code>CpuUtilizationHigh</code> in <code>cpu.test.yml</code>.

Verified fixture SHA-256 `fd8c68e3bba11a8c1f5b11260e931ceb567af205b5623ce8308b66235be57191` against <code>capture.json</code>.

Observed every 30s from 0s through 180s, relative to each test group start.

| Group | Before first observed firing | After first observed firing | Shift | Before firing intervals | After firing intervals |
| ---: | --- | --- | --- | --- | --- |
| 1 | 60s | 60s | 0s | 60s–180s | 60s–180s |

Timing gate `fire-by 90s` **Passed**. Measured from 0s through 180s.

| Group | Candidate first firing | Gate result |
| ---: | --- | --- |
| 1 | 60s | Fired by deadline |
