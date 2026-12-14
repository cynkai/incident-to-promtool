## Prometheus alert comparison

Loaded the baseline rules and fixture from bundle <code>recording.zip</code>.

Verified SHA-256 against capture summaries for 1 fixture(s).

Gate `strict`: **Failed**

| Rule version | Result | Checkpoints matched |
| --- | --- | ---: |
| Before | Passed | 6/6 |
| After | Failed | 4/6 |

### Checkpoint changes

| Incident fixture | Group | Alert | Offset | Change |
| --- | ---: | --- | --- | --- |
| <code>recording.zip!incident.test.yml</code> | 1 | <code>QueueBacklog</code> | 120s | Newly failed |
| <code>recording.zip!incident.test.yml</code> | 1 | <code>QueueBacklog</code> | 180s | Newly failed |

### After mismatches

```text
    alertname: QueueBacklog, time: 2m, 
        exp:[
            0:
              Labels:{alertname="QueueBacklog", pod="worker-1", service="checkout"}
              Annotations:{}
            ], 
        got:[
            0:
              Labels:{alertname="QueueBacklog", pod="worker-2", service="checkout"}
              Annotations:{}
            ]

    alertname: QueueBacklog, time: 3m, 
        exp:[
            0:
              Labels:{alertname="QueueBacklog", pod="worker-1", service="checkout"}
              Annotations:{}
            ], 
        got:[
            0:
              Labels:{alertname="QueueBacklog", pod="worker-3", service="checkout"}
              Annotations:{}
            ]
```
