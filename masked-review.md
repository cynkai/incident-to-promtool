## Prometheus alert comparison

Loaded the baseline rules and fixture from bundle <code>masked.zip</code>.

Verified SHA-256 against capture summaries for 1 fixture(s).

Gate `strict`: **Failed**

| Rule version | Result | Checkpoints matched |
| --- | --- | ---: |
| Before | Passed | 6/6 |
| After | Failed | 4/6 |

### Checkpoint changes

| Incident fixture | Group | Alert | Offset | Change |
| --- | ---: | --- | --- | --- |
| <code>masked.zip!incident.test.yml</code> | 1 | <code>QueueBacklog</code> | 120s | Newly failed |
| <code>masked.zip!incident.test.yml</code> | 1 | <code>QueueBacklog</code> | 180s | Newly failed |

### After mismatches

```text
    alertname: QueueBacklog, time: 2m, 
        exp:[
            0:
              Labels:{alertname="QueueBacklog", pod="masked-0001", service="checkout"}
              Annotations:{}
            ], 
        got:[
            0:
              Labels:{alertname="QueueBacklog", pod="masked-0002", service="checkout"}
              Annotations:{}
            ]

    alertname: QueueBacklog, time: 3m, 
        exp:[
            0:
              Labels:{alertname="QueueBacklog", pod="masked-0001", service="checkout"}
              Annotations:{}
            ], 
        got:[
            0:
              Labels:{alertname="QueueBacklog", pod="masked-0003", service="checkout"}
              Annotations:{}
            ]
```
