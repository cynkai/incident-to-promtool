# 알람 발화 타임라인

- [리전별 발화 시점 검사](#리전별-발화-시점-검사)
- [CI에서 발화 지연 제한](#ci에서-발화-지연-제한)
- [체크포인트 사이의 오탐 검사](#체크포인트-사이의-오탐-검사)
- [최초 발화 기한](#최초-발화-기한)
- [경보 해제 기한](#경보-해제-기한)
- [경보 재발화 횟수 제한](#경보-재발화-횟수-제한)
- [동시에 발화하는 경보 수 제한](#동시에-발화하는-경보-수-제한)
- [장애 전체의 고유 경보 인스턴스 수 제한](#장애-전체의-고유-경보-인스턴스-수-제한)
- [Git 커밋의 룰로 타임라인 재생](#git-커밋의-룰로-타임라인-재생)

`timeline`은 생성한 `.test.yml`에 `--alertname`의 기대 동작이 들어 있는 테스트 그룹을 찾아, 같은 시계열에서 기존 룰과 수정 룰의 발화 시점을 비교합니다. 예제 파일은 [결제 장애 예제](payment-demo.md#저장소에서-예제-실행)에서 만듭니다.

```sh
python3 incident_to_promtool.py timeline demo/generated/after.test.yml \
  --before demo/before.rules.yml --after demo/after.rules.yml \
  --alertname PaymentErrorsHigh --end 10m
```

`--start`(기본 `0s`)와 `--end`는 각 테스트 그룹 시작 기준의 오프셋이며, 양끝 모두 평가 간격에 맞춰 지정합니다. 보고 범위에는 시작과 끝이 모두 들어갑니다. 평가는 항상 `0s`에서 시작해 보고 범위 앞의 상태도 재현합니다. 룰 버전별로 워밍업과 선택한 모든 테스트 그룹을 합해 최대 10,000개의 평가 시점을 사용할 수 있습니다.

기본적으로 지정한 이름의 알람이 라벨 조합 하나에서라도 발화하면 해당 평가 시점을 발화로 기록합니다. 리포트에는 범위 안에서 처음 관측한 발화, 연속된 평가 시점에서 발화한 구간, 양쪽에서 모두 발화가 관측됐을 때의 첫 발화 차이(수정 − 기준)가 들어갑니다. 구간 끝은 마지막으로 발화가 관측된 시점입니다. `--end`까지 이어지는 구간의 해제 시각은 이후 관측이 있어야 판단할 수 있습니다.

결제 예제에서는 테스트 시작부터 기준 룰 `570s`, 수정 룰 `330s`에 처음 발화가 관측돼 수정 룰이 `240s` 앞섭니다. 기본 출력은 Markdown이며 `--format json`으로 JSON을 받습니다. 의존 룰은 `--before`와 `--after`를 반복해 지정하고, Kubernetes `PrometheusRule`은 `--rule-format kubernetes`를 사용합니다. `--promtool`로 실행 파일을 지정할 수 있습니다. 체크포인트에 정의한 기대 동작은 `compare`에서 검증합니다.

## 리전별 발화 시점 검사

큐 임계값을 10에서 50으로 높여도 `QueueBacklog`는 서부 리전에서 1분에 발화합니다. 0분과 3분의 체크포인트도 모두 통과합니다. 동부 리전만 검사하면 최초 발화가 1분에서 3분으로 늦어져 1분 기한을 넘깁니다. 아래 데모는 이 상황을 재현하면 성공하고, 두 리전을 각각 검사하는 `compare`는 종료 코드 `1`을 반환합니다. [리전별 결과](../../demo/region/review.md) · [검사 정책](../../demo/region/timing.policy.json)

```sh
incident-to-promtool demo --region --output-dir region-demo
cd region-demo
incident-to-promtool compare queue.test.yml --before before.rules.yml --after after.rules.yml \
  --timeline-policy timing.policy.json
```

동부만 검사하려면 `timeline`에 `--match-label region=east`를 추가합니다. `compare`, `compare-candidates`, `compare-bundle`의 개별 시간 조건에는 `--timeline-match-label region=east`를 사용합니다. GitHub Action의 `timeline-match-labels`에는 한 줄에 한 쌍씩 적습니다. 여러 쌍을 지정하면 한 알람의 최종 라벨에 모든 값이 정확히 일치해야 합니다. UTF-8 라벨 이름을 사용할 수 있고, 값은 비워 둘 수 없습니다. `alertname`과 `__name__`은 예약된 이름입니다. 체크포인트에서는 모든 알람 인스턴스를 계속 검증합니다.

조건을 만족하는 인스턴스 중 하나라도 발화하면 해당 시점을 발화로 기록합니다. 동부의 서비스별 기한을 따로 확인하려면 각 검사에 `region`과 `service`를 함께 지정합니다. `promtool`의 JUnit 결과에서 라벨을 읽을 수 없으면 종료 코드 `2`로 중단합니다.

발화·해제 기한과 재발화 한도는 지정한 라벨의 발화를 기대하는 체크포인트가 있는 그룹을 검사합니다. 최대 지연은 해당 라벨로 기준 룰이 실제 발화한 그룹을 검사합니다. [동부의 타임라인 명령](../alert-rules.md#check-alert-timing-by-region)

## CI에서 발화 지연 제한

`--max-delay`를 지정하면 `0s`부터 `--end`까지 관측한 최초 발화에 지연 게이트를 적용합니다. `--start`는 타임라인의 표시 범위를 정합니다. 기준 룰이 발화한 그룹마다 수정 룰도 `--end`까지 발화해야 하고, 최초 발화 차이(수정 − 기준)는 허용치 이하여야 합니다. 허용치와 같아도 통과합니다. `--max-delay 0s`는 기준과 같거나 더 이른 발화를 허용합니다.

기준 발화가 관측된 그룹만 지연을 검사합니다. 그런 그룹이 하나도 없으면 판정 근거가 부족해 게이트가 실패합니다.

```sh
python3 incident_to_promtool.py timeline demo/generated/after.test.yml \
  --before demo/after.rules.yml --after demo/before.rules.yml \
  --alertname PaymentErrorsHigh --start 9m --end 10m --max-delay 1m
```

`9m`부터 표시한 타임라인에서는 `30s` 차이가 보입니다. 게이트는 `0s`부터의 발화 지연 `240s`를 사용해 `1m` 한도를 초과한 것으로 판정합니다. Markdown에는 게이트 판정과 그 근거를 별도 표로 표시합니다.

`--max-delay`와 `--format json`을 같이 사용하면 JSON의 `gate`에 `mode`(`max-delay`), `max_delay_ms`, `passed`, `checked_groups`, `groups`가 들어갑니다. `groups`의 각 항목은 `group`, `status`, `before_first_firing_offset_ms`, `after_first_firing_offset_ms`, `first_firing_delta_ms`를 기록합니다. 이 시점과 차이는 `0s`부터 관측한 결과입니다. `status`는 `passed`, `delayed`, `missing_after`, `no_baseline` 중 하나입니다.

종료 코드는 게이트 없이 보고를 완료했거나 게이트를 통과했을 때 `0`, 게이트 실패 `1`, 입력 또는 실행 오류 `2`입니다.

`compare`, `compare-candidates`, `compare-bundle`에서 체크포인트와 타임라인을 함께 검사하려면 `--timeline-alertname`, `--timeline-end`와 함께 `--timeline-max-delay`, `--timeline-quiet-through`, `--timeline-fire-by`, `--timeline-resolve-by`, `--timeline-max-refires`, `--timeline-max-firing-instances`, `--timeline-max-distinct-instances` 중 필요한 조건을 지정합니다. 입력이 여러 개면 테스트 파일은 `--timeline-fixture`, 번들은 `--timeline-bundle`로 선택합니다. 여러 검사는 `--timeline-policy`로 구성할 수 있습니다. [발화 지연 정책](ci.md#발화-지연-정책)

## 체크포인트 사이의 오탐 검사

`QueueBacklog`에서 `for: 2m`을 제거해도 0분과 4분에는 발화하지 않고 7분에는 발화해 체크포인트 3개를 모두 통과합니다. 하지만 수정 룰은 2분에 큐가 잠깐 밀렸을 때도 한 번 발화합니다. 5분부터 부하가 이어지면 수정 룰은 5분에 다시 발화하고 기준 룰은 7분에 처음 발화합니다. [오탐 검사 보고서](../../demo/quiet/review.md)

```sh
incident-to-promtool demo --quiet --output-dir quiet-demo
cd quiet-demo
incident-to-promtool timeline queue.test.yml --before before.rules.yml --after after.rules.yml \
  --alertname QueueBacklog --start 5m --end 8m --quiet-through 4m --fire-by 7m
```

데모는 오탐을 재현하면 종료 코드 `0`을 반환합니다. 위 `timeline` 명령은 5분부터 타임라인을 표시해도 0초부터 4분까지 양끝을 포함한 모든 평가 시점을 검사합니다. 2분에 발화한 기록이 있어 종료 코드는 `1`입니다. [체크포인트와 함께 검사하는 명령](../alert-rules.md#catch-a-false-alarm-between-checkpoints)

해당 경보의 체크포인트가 있는 모든 테스트 그룹을 검사합니다. 발화를 기대하는 체크포인트가 없어도 됩니다. 지정한 라벨에 맞는 수정 룰의 경보가 하나라도 발화하면 실패합니다. 대기 상태(`pending`)와 기준 룰의 발화는 판정에 영향을 주지 않습니다. JSON의 `quiet_gate.groups`에서 그룹별 최초 발화 시각과 발화한 평가 시점 수를 확인할 수 있습니다.

`timeline`은 룰이 없어도 무발화 검사를 통과할 수 있습니다. 룰이 남아 있는지도 확인하려면 [`compare`의 `--alert-coverage referenced`](compare.md#경보-이름-변경과-테스트-누락-검사)를 사용합니다. 이후 부하가 지속될 때 경보가 울리는지 확인하려면 발화를 기대하는 체크포인트와 `--fire-by`를 함께 지정합니다.

`--quiet-through`는 `--end` 이하여야 하며 `--fire-by`와 함께 쓸 때는 그 기한보다 일러야 합니다. 정책에는 `"quiet_through": "4m"`, GitHub Action에는 `timeline-quiet-through: '4m'`을 사용합니다.

평가 주기가 1분이면 `--quiet-through 1m --fire-by 90s`는 두 조건을 만족하는 평가 시점이 없어 종료 코드 `2`를 반환합니다. 해제 기한을 함께 설정한다면 발화 후 해제를 관측할 평가 시점도 하나 더 필요합니다.

이 예제에서 대기 시간 `for`를 1분과 2분으로 두면 오탐 없이 각각 6분과 7분에 발화합니다. 3분으로 두면 8분에 울려 기한을 넘깁니다. 포크에서 **Payment replay demo → Run workflow → quiet**를 선택하면 `payment-queue-quiet`에 네 후보의 비교 결과와 통과한 두 규칙을 담은 `passing-rules.zip`이 저장됩니다. [대기 시간별 결과](../../demo/quiet/holds.md)

데모의 `checkout-1m.patch`는 기준 룰의 `for: 2m` 한 줄만 `for: 1m`으로 바꿉니다. [패치 적용 예제](../alert-rules.md#catch-a-false-alarm-between-checkpoints)는 기준 룰의 복사본에 적용한 다음 검사를 통과한 규칙과 일치하는지 확인합니다.

## 최초 발화 기한

`--fire-by`는 테스트 그룹 시작을 기준으로 수정 룰의 최초 발화 기한을 정합니다. 기한은 `--end` 이하여야 하며, 기한과 같은 시점에 발화해도 통과합니다. 게이트는 `0s`부터 `--end`까지 관측한 최초 발화를 사용합니다. `--start`는 표시 범위의 시작입니다.

선택한 알람이 체크포인트의 `exp_alerts`에 있는 그룹만 검사합니다. 라벨을 지정한 경우에는 그 라벨이 모두 일치해야 합니다. 발화를 기대하는 그룹이 하나도 없으면 입력 오류(`2`)입니다. 기준 룰의 발화 여부와 관계없이 수정 룰의 발화 시점으로 판정합니다.

```sh
python3 incident_to_promtool.py timeline demo/generated/after.test.yml \
  --before demo/before.rules.yml --after demo/before.rules.yml \
  --alertname PaymentErrorsHigh --end 10m --max-delay 0s --fire-by 7m
```

두 룰의 최초 발화 시점이 `570s`로 같으므로 상대 지연 검사는 통과합니다. 수정 룰은 `7m` 기한을 넘겨 기한 검사가 실패하며, 명령은 `1`로 종료합니다.

`--format json`에서 `gate`는 `--max-delay` 판정입니다. `--fire-by`를 지정하면 `deadline_gate`에 `mode`(`fire-by`), `fire_by_ms`, `passed`, `checked_groups`, `groups`를 추가합니다. 각 그룹에는 `after_first_firing_offset_ms`와 `passed`, `late`, `missing_after` 중 하나인 `status`가 들어갑니다. `--fire-by`를 지정한 리포트의 최상위 `passed`는 발화 조건 전체의 판정입니다.

## 경보 해제 기한

결제 큐 예제는 0분에 정상, 2분에 발화, 6분에 정상인지를 검사합니다. 큐 깊이는 3분에 임계값 아래로 내려갑니다. 두 후보 모두 체크포인트와 2분 발화 기한을 지킵니다. 4분 해제 기한을 함께 검사하면 차이가 보입니다.

| 후보 룰 | 체크포인트 | 최초 발화 | 최종 해제 | 4분 해제 기한 |
| --- | ---: | ---: | ---: | --- |
| 기본 룰 | 3/3 | 2분 | 3분 | 통과 |
| `keep_firing_for: 2m` | 3/3 | 2분 | 5분 | 실패 |

설치한 CLI에서 `incident-to-promtool demo --recovery`를 실행하거나, 저장소 루트에서 `bash scripts/demo.sh --recovery`를 실행하세요. `--output-dir queue-replay`를 추가하면 새 디렉터리에 입력과 Markdown·JSON·JUnit 보고서가 저장됩니다. 데모는 표의 차이가 재현되면 성공합니다. 아래 비교 명령을 직접 실행하면 두 번째 후보가 해제 기한을 넘겨 종료 코드 `1`이 반환됩니다. [예제 시계열과 룰](../../demo/recovery)

```sh
python3 incident_to_promtool.py demo/recovery/incident.json \
  --matrix demo/recovery/incident.matrix.json --output queue.test.yml
python3 incident_to_promtool.py compare-candidates queue.test.yml \
  --before demo/recovery/baseline.rules.yml \
  --candidate immediate demo/recovery/baseline.rules.yml \
  --candidate held demo/recovery/keep-firing.rules.yml \
  --timeline-alertname PaymentQueueBacklog --timeline-end 6m \
  --timeline-fire-by 2m --timeline-resolve-by 4m
```

`timeline --resolve-by`는 발화를 기대하는 체크포인트가 있는 그룹마다 마지막 발화 다음의 조용한 평가 시점을 최종 해제로 기록합니다. 후보가 기한까지 해제되고 `--end`까지 다시 발화하지 않으면 통과합니다. 기한은 그룹 시작 기준이며 평가 사이에 둘 수 있습니다. 기한과 정확히 같은 시점에 해제돼도 통과합니다. 해제 후 재발화하면 마지막 발화를 기준으로 다시 계산합니다. `--start`로 표시 범위를 줄여도 판정에는 0부터의 기록을 사용합니다. 해제를 확인할 수 있도록 정상화 이후의 표본까지 캡처하세요.

JSON의 `resolution_gate.groups`에는 그룹별 기준 룰과 후보 룰의 마지막 발화 및 해제 시점이 밀리초로 들어갑니다. `status`는 기한 내 해제(`passed`), 기한 이후 해제(`late`), 마지막 평가에서 발화 중(`still_firing`), 발화 미관측(`missing_after`)을 구분합니다. 후자의 세 상태는 실패입니다. 발화를 기대하는 그룹이 하나도 없거나 기한이 `--end`를 넘으면 입력 오류(`2`)입니다.

## 경보 재발화 횟수 제한

결제 큐 깊이가 3분에 한 번 임계값 아래로 내려갔다가 4분에 다시 올라옵니다. 7분부터는 임계값 아래에 머뭅니다. 아래 후보는 모두 체크포인트 세 개를 충족하고 2분에 처음 발화합니다. 재생 시작 후 9분까지 해제되고 중간에 다시 울리지 않아야 한다는 조건을 걸면 차이가 보입니다.

| `keep_firing_for` | 재발화 | 최종 해제 | 판정 |
| --- | --- | ---: | --- |
| 생략 | 5분에 1회 | 7분 | 재발화 한도 초과 |
| `2m` | 0회 | 9분 | 통과 |
| `4m` | 0회 | 11분 | 해제 기한 초과 |

설치한 CLI나 저장소의 `bash scripts/demo.sh --flapping`으로 재현할 수 있습니다. 아래 첫 명령은 이 결과를 재현하면 성공하고, 입력과 비교 보고서를 새 디렉터리에 저장합니다. 두 번째 명령은 `keep_firing_for`를 생략한 후보를 다시 검사합니다. 5분(`300s`)에 발생한 재발화를 보고하고 코드 `1`로 종료합니다.

```sh
incident-to-promtool demo --flapping --output-dir queue-dip
cd queue-dip
incident-to-promtool timeline queue.test.yml \
  --before keep-firing.rules.yml --after baseline.rules.yml \
  --alertname PaymentQueueBacklog --end 12m --fire-by 2m --resolve-by 9m --max-refires 0
```

`--max-refires N`은 경보가 처음 발화한 뒤, 한 번 이상의 평가 시점에서 조용해졌다가 다시 발화한 횟수를 셉니다. 지정한 경보 이름의 라벨 조합 중 하나라도 발화 중이면 같은 발화 구간이 이어집니다. Alertmanager의 알림 전송 주기는 별도로 설정됩니다. 각 그룹의 시작부터 `--end`까지 검사하므로 `--start`로 표를 잘라도 한도 판정은 같습니다.

발화를 기대하는 체크포인트가 있는 그룹마다 후보가 한 번 이상 발화하고 재발화가 `N`회 이하면 통과합니다. JSON의 `refire_gate.groups`에는 기준·후보의 재발화 횟수와 처음 한도를 넘은 평가 시점(`first_excess_refire_offset_ms`)이 담깁니다. 한 번도 발화하지 않으면 횟수는 `null`이고, 후보의 판정은 `missing_after`입니다. 정책 JSON에서는 정수로 `"max_refires": 0`, GitHub Action에서는 `timeline-max-refires: '0'`을 지정합니다.

## 동시에 발화하는 경보 수 제한

큐 임계값을 100에서 10으로 낮춰도 `QueueBacklog`는 1분에 발화하고 5분에 해제되며 재발화하지 않습니다. 0분, 1분, 4분, 5분의 체크포인트도 모두 통과합니다. 그 사이에 경보가 울리는 파드 수는 **2분에 2개, 3분에 3개**까지 늘어납니다. [동시 발화 보고서](../../demo/fanout/review.md)

```sh
incident-to-promtool demo --fanout --output-dir fanout-demo
cd fanout-demo
incident-to-promtool compare queue.test.yml --before before.rules.yml --after after.rules.yml \
  --capture-summary capture.json --timeline-alertname QueueBacklog --timeline-end 5m \
  --timeline-fire-by 1m --timeline-resolve-by 5m --timeline-max-refires 0 \
  --timeline-max-firing-instances 1
```

데모는 이 상황을 재현하면 `0`으로 종료합니다. 위 비교는 2분에 처음으로 한도 1개를 넘어 `1`로 종료합니다. `--timeline-match-label pod=worker-1`을 추가하면 해당 파드만 집계하므로 다른 두 파드의 발화는 검출하지 못합니다.

이 예제에서 임계값을 **50**으로 바꾸면 `worker-1`에서만 경보가 울려 동시 발화 한도와 체크포인트 4개를 모두 통과합니다. 운영 환경의 임계값은 해당 큐의 장애 데이터로 검증하세요.

```sh
sed 's/queue > 10$/queue > 50/' after.rules.yml > fixed.rules.yml
incident-to-promtool compare queue.test.yml --before after.rules.yml --after fixed.rules.yml \
  --capture-summary capture.json --timeline-alertname QueueBacklog --timeline-end 5m \
  --timeline-fire-by 1m --timeline-resolve-by 5m --timeline-max-refires 0 \
  --timeline-max-firing-instances 1
```

포크에서 **Payment replay demo → Run workflow → fanout**을 실행하면 `review.md`와 `fixed.md`를 함께 받을 수 있습니다.

`timeline`에서는 `--max-firing-instances 1`, [정책](ci.md#발화-지연-정책)에서는 `"max_firing_instances": 1`, GitHub Action에서는 `timeline-max-firing-instances: '1'`을 사용합니다. 발화를 기대하는 체크포인트가 없어도 해당 경보의 체크포인트가 있는 그룹마다 `0s`부터 `--end`까지 검사합니다. `--start`로 표시 범위를 줄여도 검사 범위는 같습니다.

각 평가 시점에 지정한 라벨 조건을 만족하며 발화 중인 경보의 최종 라벨 조합을 중복 없이 셉니다. Alertmanager는 여러 경보를 하나의 알림으로 묶을 수 있습니다. 수정 룰의 동시 발화 수가 한도 이하면 통과합니다. 한도는 0 이상의 정수로, `0`은 전체 구간에서 발화를 금지하므로 발화·해제 기한, 최대 지연, 재발화 한도와 함께 사용할 수 없습니다.

`review.json`의 `timeline.instance_gate.groups`에서 그룹별 기준·수정 룰의 최대 동시 발화 수(`before_peak`, `after_peak`)와 그 수에 처음 도달한 시각(`before_peak_offset_ms`, `after_peak_offset_ms`)을 확인할 수 있습니다. 한도를 넘으면 `status`가 `too_many_instances`이고 최초 초과 시각(`first_excess_offset_ms`), 당시 발화 수(`first_excess_count`), 초과한 평가 시점 수(`excess_ticks`)가 기록됩니다.

## 장애 전체의 고유 경보 인스턴스 수 제한

![2분에는 누적 2개, 3분에는 누적 3개가 발화했습니다. 4분에 원래 파드가 다시 선택돼도 누적 개수는 그대로입니다.](../../demo/churn/timeline.svg)

서비스마다 최근 2분간 평균 큐 깊이가 가장 큰 파드를 `topk`로 선택하면 1분부터 4분까지 `worker-1`에서만 경보가 울립니다. 최신 값으로 비교하면 매분 `worker-1 → worker-2 → worker-3 → worker-1` 순서로 대상이 바뀝니다. 두 룰 모두 체크포인트 4개와 동시 발화 한도 1개를 통과하지만, 장애 전체에서 경보가 울린 파드는 **1개에서 3개**로 늘어납니다. [고유 인스턴스 검사 보고서](../../demo/churn/review.md)

```sh
incident-to-promtool demo --churn --output-dir churn-demo
cd churn-demo
incident-to-promtool compare queue.test.yml --before before.rules.yml --after after.rules.yml \
  --capture-summary capture.json --timeline-alertname QueueBacklog --timeline-end 5m \
  --timeline-fire-by 1m --timeline-resolve-by 5m --timeline-max-refires 0 \
  --timeline-max-firing-instances 1 --timeline-max-distinct-instances 1
```

데모는 이 상황을 재현하면 `0`으로 종료합니다. 위 비교는 2분에 `worker-2`에서 두 번째 고유 인스턴스가 발화해 `1`로 종료합니다. `--before after.rules.yml --after before.rules.yml`로 순서를 바꿔 평균을 쓰던 룰로 복원하면 두 한도를 모두 통과합니다. 포크에서 **Payment replay demo → Run workflow → churn**을 실행하면 `review.md`와 `restored.md`를 함께 받을 수 있습니다.

`timeline`에서는 `--max-distinct-instances 1`, [정책](ci.md#발화-지연-정책)에서는 `"max_distinct_instances": 1`, GitHub Action에서는 `timeline-max-distinct-instances: '1'`을 사용합니다. 해당 경보의 체크포인트가 있는 그룹마다 `0s`부터 `--end`까지 검사합니다. 발화를 기대하는 체크포인트가 없어도 되며 `--start`로 표시 범위를 줄여도 검사 구간은 같습니다.

조건에 맞는 최종 라벨 조합이 같으면 잠시 해제됐다 다시 발화하거나 주석이 바뀌어도 한 번만 셉니다. Alertmanager의 알림 수는 그룹화 설정에 따라 달라집니다.

`review.json`의 `timeline.distinct_instance_gate.groups`에는 고유 인스턴스 수(`before_distinct`, `after_distinct`)와 값이나 존재 여부가 달라지는 라벨 키(`before_varying_labels`, `after_varying_labels`)가 기록됩니다. 이 예제에서 수정 룰의 인스턴스를 구분하는 키는 `pod`입니다. 한도를 넘으면 `status`가 `too_many_distinct_instances`이고 최초 초과 시각(`first_excess_offset_ms`)과 그때까지의 고유 인스턴스 수(`first_excess_count`)가 기록됩니다.

## Git 커밋의 룰로 타임라인 재생

`timeline`에서도 `--before-ref`와 `--after-ref`를 지정해 각 커밋의 룰을 읽을 수 있습니다. 두 커밋의 공통 경로를 `--rule-file`로 제공하거나, `--before-rule-file`과 `--after-rule-file`로 양쪽 목록을 각각 제공합니다. 룰 경로는 저장소 루트 기준이며 각 옵션을 반복할 수 있습니다. `--repo DIR`을 생략하면 현재 디렉터리의 Git 저장소를 사용합니다.

`--fixture-ref`를 지정하면 그 커밋에서 테스트 파일과 선택한 `--capture-summary` 파일 한 개를 읽습니다. 두 경로는 저장소 루트 기준입니다. `--fixture-ref`를 생략하면 현재 디렉터리 기준의 로컬 경로나 절대 경로를 사용합니다. 캡처 요약을 제공하면 테스트 파일의 SHA-256을 검증합니다.

```sh
python3 incident_to_promtool.py timeline tests/fixtures/payment.test.yml \
  --before-ref 'HEAD^1' --after-ref HEAD --rule-file prometheus/payment.rules.yml \
  --fixture-ref 'HEAD^1' --capture-summary tests/fixtures/payment.capture.json \
  --alertname PaymentErrorsHigh --end 10m --max-delay 1m --format json
```

룰을 읽는 두 Git ref와 선택한 테스트 ref를 로컬에 가져와야 합니다. GitHub Actions에서는 `fetch-depth: 0`으로 필요한 이력을 가져올 수 있습니다. PR의 두 커밋을 직접 비교하려면 `github.event.pull_request.base.sha`와 `github.event.pull_request.head.sha`를 기준 및 수정 ref로 사용합니다.

Git 리포트는 확정된 커밋 ID와 사용한 룰 경로를 기록합니다. JSON에서는 `commits`와 `rule_files`로 확인할 수 있습니다. `--fixture-ref`는 `fixture_commit`을, `--capture-summary`는 검증한 요약의 경로 `capture_summary`를 추가합니다. 둘 중 하나를 지정하면 테스트의 해시 `fixture_sha256`도 포함합니다.
