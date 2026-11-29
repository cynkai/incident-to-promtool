## Candidate review

<code>for=1m, keep&#95;firing&#95;for=1m</code> passed in 2 recorded comparisons with the same ordered rule files.

| Stage | Archive | Checkpoint gate | Candidate checkpoints matched | Recorded timing |
| ---: | --- | --- | ---: | --- |
| 1 | <code>training-passing.zip</code> | <code>strict</code> passed | 6/6 | Policy 2/2 checks passed |
| 2 | <code>holdout-passing.zip</code> | <code>strict</code> passed | 3/3 | No timing checks recorded |

### Fixtures

| Stage | Incident fixture | Candidate checkpoints matched |
| ---: | --- | ---: |
| 1 | <code>queue.test.yml</code> | 3/3 |
| 1 | <code>recovery.test.yml</code> | 3/3 |
| 2 | <code>spike.test.yml</code> | 3/3 |

No recorded fixture SHA-256 is shared across stages.

### Candidate timing

First firing is shown within each window. Timing gates evaluate from 0s through the window's end.

| Stage | Fixture and alert | Observation window | Configured limits | Candidate observations |
| ---: | --- | --- | --- | --- |
| 1 | <code>queue.test.yml</code><br><code>PaymentQueueBacklog</code> | 0s–720s | Fire by 120s, Resolve by 540s, Max refires 0 | Group 1 — first observed firing at 120s, resolved at 480s (passed), 0 refires |
| 1 | <code>recovery.test.yml</code><br><code>PaymentQueueBacklog</code> | 0s–360s | Fire by 120s, Resolve by 240s, Max refires 0 | Group 1 — first observed firing at 120s, resolved at 240s (passed), 0 refires |

### Rule files in replay order

1. SHA-256 <code>22f99485677ecb43cdeff108e794e2624eedc444dcd0dbe49e07e8a9d45c9d6f</code>
