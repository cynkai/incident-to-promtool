## Prometheus alert rule candidates

Replayed 2 of 2 previously passing candidates from <code>training-passing.zip</code>. The original checkpoint gate was <code>strict</code>.

The original sweep varied <code>for</code> and <code>keep&#95;firing&#95;for</code> for alert <code>PaymentQueueBacklog</code>.

Baseline rules <code>baseline.rules.yml</code> matched 3/3 checkpoints.

Current checkpoint gate <code>strict</code>. Overall result **Failed**.

| Candidate | Checkpoints matched | Newly failed | Fixed | Checkpoint gate | Overall |
| --- | --- | --- | --- | --- | --- |
| <code>for=0s, keep&#95;firing&#95;for=1m</code> | 1/3 | 2 | 0 | Failed | Failed |
| <code>for=1m, keep&#95;firing&#95;for=1m</code> | 3/3 | 0 | 0 | Passed | Passed |

### First blocking checkpoint per candidate

Use `--json-report FILE` for the full checkpoint diagnostics.

| Candidate | Incident fixture | Group | Alert | Offset | Change |
| --- | --- | ---: | --- | --- | --- |
| <code>for=0s, keep&#95;firing&#95;for=1m</code> | <code>spike.test.yml</code> | 1 | <code>PaymentQueueBacklog</code> | 60s | Newly failed |
