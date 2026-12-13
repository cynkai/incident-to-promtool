## Prometheus alert parameter sweep

Tested <code>for</code> for alert <code>QueueBacklog</code>. Rows follow the supplied value order.

**Values that passed every configured gate across all fixtures** <code>1m</code>, <code>2m</code>.

Baseline rules <code>before.rules.yml</code> matched 3/3 checkpoints.

Checkpoint gate <code>strict</code>. Overall result for all tested values **Failed**.

| Tested value | Checkpoints matched | Newly failed | Fixed | Checkpoint gate | Timing gate | Overall |
| --- | --- | --- | --- | --- | --- | --- |
| <code>0s</code> | 3/3 | 0 | 0 | Passed | Failed | Failed |
| <code>1m</code> | 3/3 | 0 | 0 | Passed | Passed | Passed |
| <code>2m</code> | 3/3 | 0 | 0 | Passed | Passed | Passed |
| <code>3m</code> | 2/3 | 1 | 0 | Failed | Failed | Failed |

### First blocking checkpoint per candidate

Use `--json-report FILE` for the full checkpoint diagnostics.

| Candidate | Incident fixture | Group | Alert | Offset | Change |
| --- | --- | ---: | --- | --- | --- |
| <code>3m</code> | <code>queue.test.yml</code> | 1 | <code>QueueBacklog</code> | 420s | Newly failed |

### First blocking timing check per candidate

Checks follow policy order. Offsets are measured from the start of the test group.

| Candidate | Incident fixture | Alert | Group | Requirement | Observation |
| --- | --- | --- | ---: | --- | --- |
| <code>0s</code> | <code>queue.test.yml</code> | <code>QueueBacklog</code> | 1 | Quiet through 240s | First fired at 120s (1 firing tick) |
| <code>3m</code> | <code>queue.test.yml</code> | <code>QueueBacklog</code> | 1 | Fire by 420s | First fired at 480s |

### First observed firing

Times are offsets from each test group's start.

| Candidate | Incident fixture | Alert | Group | Observation window | Baseline first firing | Candidate first firing | Timing checks |
| --- | --- | --- | ---: | --- | --- | --- | --- |
| <code>0s</code> | <code>queue.test.yml</code> | <code>QueueBacklog</code> | 1 | 0s–480s | 420s | 120s | Fire by 420s (Passed)<br>Quiet through 240s — First fired at 120s (1 firing tick) |
| <code>1m</code> | <code>queue.test.yml</code> | <code>QueueBacklog</code> | 1 | 0s–480s | 420s | 360s | Fire by 420s (Passed)<br>Quiet through 240s — Stayed quiet |
| <code>2m</code> | <code>queue.test.yml</code> | <code>QueueBacklog</code> | 1 | 0s–480s | 420s | 420s | Fire by 420s (Passed)<br>Quiet through 240s — Stayed quiet |
| <code>3m</code> | <code>queue.test.yml</code> | <code>QueueBacklog</code> | 1 | 0s–480s | 420s | 480s | Fire by 420s (Late)<br>Quiet through 240s — Stayed quiet |
