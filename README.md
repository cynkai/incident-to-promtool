# Catch the two checks a rule change slipped through

![One alert fires throughout the spike, but the candidate switches pods twice before returning to the original pod.](timeline.svg)

Run these tests from the extracted directory using [promtool 3.9 or newer](https://github.com/prometheus/prometheus/releases/tag/v3.11.0). They work offline and need no server or Python installation.

```sh
promtool test rules handpicked.test.yml
promtool test rules queue.test.yml
promtool test rules candidate.test.yml
```

The **third command should fail** with two mismatches. [See the comparison](review.md).

| Test | Rule | Checks matched | Expected exit code |
| --- | --- | ---: | ---: |
| [handpicked.test.yml](handpicked.test.yml) | [Latest queue depth](after.rules.yml) | 4/4 | 0 |
| [queue.test.yml](queue.test.yml) | [Two-minute rolling average](before.rules.yml) | 6/6 | 0 |
| [candidate.test.yml](candidate.test.yml) | [Latest queue depth](after.rules.yml) | 4/6 | 1 |

The handpicked checks at 0m, 1m, 4m and 5m miss the change. At **2m** the candidate selects `worker-2`. At **3m** it selects `worker-3`. The baseline stays on `worker-1` at both evaluations. The two six-check files differ only in `rule_files`. Switching the candidate back to the original rolling average restores all six matches.

## Make your own test

Use a Python 3.10+ virtual environment and put `promtool` on your PATH. Run these commands from this directory.

```sh
python -m pip install 'incident-to-promtool @ https://github.com/cynkai/incident-to-promtool/archive/refs/tags/v0.22.0.zip'
incident-to-promtool record record.json --matrix incident.matrix.json \
  --alertname QueueBacklog --output rebuilt.test.yml --summary-format json > rebuilt.json
promtool test rules rebuilt.test.yml
```

[record.json](record.json) has no handwritten expectations. The CLI uses the [baseline](before.rules.yml) and [samples](incident.matrix.json) to record all six evaluations, including silence at both ends. The rebuilt test matches [queue.test.yml](queue.test.yml) byte for byte. [capture.json](capture.json) identifies the original test and the rule file by SHA-256.

To regenerate the [Markdown](review.md), [JSON](review.json) and [JUnit](review.xml) reports, run the comparison below. It exits **1** when the candidate fails. Exchange the two rule paths to see the fix pass.

```sh
incident-to-promtool compare queue.test.yml --capture-summary capture.json \
  --before before.rules.yml --after after.rules.yml \
  --json-report check.json --junit-report check.xml
```

All data here is synthetic. Review the behavior you record before accepting it as the expected outcome. Review metric values, labels and annotations before sharing tests built from your own incidents.

[Project](https://github.com/cynkai/incident-to-promtool) · [Full guide](https://github.com/cynkai/incident-to-promtool/blob/v0.22.0/README.md#generate-a-regression-test) · [한국어 사용 가이드](https://github.com/cynkai/incident-to-promtool/blob/v0.22.0/README.md#장애-기록으로-promtool-테스트-만들기)
