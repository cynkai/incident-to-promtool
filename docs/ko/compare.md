# 룰 변경 전후 비교

- [경보 이름 변경과 테스트 누락 검사](#경보-이름-변경과-테스트-누락-검사)
- [한 장애에서 여러 후보 룰 비교](#한-장애에서-여러-후보-룰-비교)
- [JSON 리포트](#json-리포트)
- [JUnit XML 리포트](#junit-xml-리포트)
- [Git 커밋으로 비교](#git-커밋으로-비교)

[결제 장애 예제](payment-demo.md#저장소에서-예제-실행)에서 생성한 테스트의 시계열과 기대 동작을 그대로 사용해 두 룰을 오프라인으로 검증합니다. 리포트는 표준 출력으로 나오므로 파일에 저장해 PR에 붙일 수 있습니다.

```sh
python3 incident_to_promtool.py compare demo/generated/after.test.yml \
  --before demo/before.rules.yml --after demo/after.rules.yml > demo/generated/review.md
```

비교 입력은 이 CLI가 JSON 문법으로 생성한 `.test.yml` 파일입니다. 파일을 하나 지정하거나 여러 장애 파일을 이어서 지정할 수 있습니다. 같은 파일은 한 번씩 지정합니다. 리포트에는 전체 검사 건수와 장애별 검사 건수, 기대 동작과 달랐던 결과가 표시됩니다. 의존 룰 파일은 `--before`와 `--after`를 각각 반복해서 지정하세요. `--promtool /path/to/promtool`로 실행 파일을 지정할 수 있습니다.

기본 `--gate strict`에서는 수정 룰이 모든 체크포인트를 통과해야 합니다. `--gate regressions`에서는 기존 룰에서 통과하고 수정 룰에서 실패한 체크포인트가 있을 때 체크포인트 검사가 실패합니다. 같은 검사는 테스트 파일, 테스트 그룹, 알람 이름, 테스트 시작부터의 평가 시점으로 식별합니다.

리포트에는 게이트 결과와 새로 실패한 검사(`Newly failed`), 다시 통과한 검사(`Fixed`), 여전히 실패하는 검사(`Still failing`)가 표시됩니다. `regressions`에서 게이트를 통과해도 기존 실패는 리포트에 남습니다. 종료 코드는 게이트 통과 `0`, 게이트 실패 `1`, 입력 또는 `promtool` 실행 오류 `2`입니다. 실행 오류는 두 모드 모두 로그에 표시됩니다.

캡처 요약을 보관했다면 `--capture-summary PATH`로 비교에 사용할 테스트 파일이 생성 당시와 같은지 검증할 수 있습니다. 이 옵션을 쓸 때는 위치 인자로 지정한 테스트 파일마다 하나씩, 같은 순서로 요약을 지정합니다. v1 요약의 `fixture_sha256`을 테스트 파일 바이트의 SHA-256과 대조합니다. 요약이 유효하지 않거나 해시가 다르면 `promtool` 실행 전에 종료 코드 `2`를 반환합니다. [캡처 요약 JSON](capture.md#캡처-요약-json)

## 경보 이름 변경과 테스트 누락 검사

`QueueBacklog`를 `CheckoutQueueBacklog`로 바꿔도 0분과 4분의 무발화 체크포인트는 모두 통과합니다. 2분에 큐가 잠깐 밀리지만 `for: 2m` 조건을 채우지 못해 4분까지 발화하지 않습니다. 이때 `--alert-coverage all`을 쓰면 기존 이름의 룰이 사라졌고 새 이름을 검사하는 테스트도 없다는 사실을 함께 확인할 수 있습니다. [검사 보고서](../../demo/missing_rule/review.md)

[`review` 옵션으로 CLI와 PyYAML 설치](../alert-rules.md#catch-a-renamed-alert) 후 다음 명령을 실행합니다.

```sh
incident-to-promtool demo --missing-rule --output-dir missing-demo
cd missing-demo
incident-to-promtool compare queue.test.yml --before before.rules.yml --after after.rules.yml \
  --capture-summary capture.json --timeline-alertname QueueBacklog --timeline-end 4m \
  --timeline-quiet-through 4m --alert-coverage all
```

데모는 누락을 재현하면 `0`, 위 비교는 누락을 검출해 `1`로 종료합니다. `compare`, `compare-candidates`, `compare-bundle`에서 후보별로 모든 입력의 체크포인트를 모아 경보 이름을 정확히 대조합니다. 기록 룰은 제외합니다.

| `--alert-coverage` | 통과 조건 |
| --- | --- |
| `referenced` | 체크포인트에 등장하는 모든 경보 이름이 후보 룰에 있습니다. |
| `all` | `referenced` 조건을 만족하고 후보의 모든 경보 이름에 체크포인트가 있습니다. |
| `positive` | `all` 조건을 만족하고 각 이름에 발화를 기대하는 체크포인트가 하나 이상 있습니다. |

이 검사는 `--gate regressions`에서도 독립적으로 실패할 수 있습니다. 같은 이름을 쓰는 룰이나 인스턴스가 여러 개여도 이름별로 한 번 판정합니다. 인스턴스별 동작은 [라벨을 지정한 발화 검사](timeline.md#리전별-발화-시점-검사)로 확인합니다.

`missing-demo`에서 두 룰 파일의 순서를 바꿔 원래 이름을 복원하고, **7분**에 경보가 울려야 하는 두 번째 장애를 함께 재생합니다. 이름을 바꾼 룰은 **4/5**, 복원한 룰은 **5/5**를 통과합니다.

```sh
incident-to-promtool demo --quiet --output-dir sustained > /dev/null
incident-to-promtool compare queue.test.yml sustained/queue.test.yml \
  --capture-summary capture.json --capture-summary sustained/capture.json \
  --before after.rules.yml --after before.rules.yml --alert-coverage positive
```

포크한 저장소의 [Payment replay demo](https://github.com/cynkai/incident-to-promtool/actions/workflows/payment-demo.yml)에서 **Run workflow → missing-rule**을 선택하면 두 비교를 모두 실행할 수 있습니다.

## 한 장애에서 여러 후보 룰 비교

`compare-candidates`는 하나 이상의 장애 fixture에 기준 룰을 한 번 실행하고, 같은 체크포인트와 타이밍 조건으로 후보를 차례로 검사합니다. 예를 들어 결제 예제에서 만든 `payment-on-time/`과 `payment-late/`가 나란히 있다면 다음처럼 실행합니다.

```sh
cd payment-on-time
incident-to-promtool compare-candidates payment.test.yml --capture-summary capture.json \
  --before before.rules.yml \
  --candidate on-time after.rules.yml --candidate late ../payment-late/after.rules.yml \
  --timeline-alertname PaymentErrorsHigh --timeline-end 10m --timeline-fire-by 7m \
  --json-report candidates.json --junit-report candidates.xml
```

재생 시작 후 `on-time`은 7분에 발화해 체크포인트 2개를 모두 충족합니다. `late`는 7분 30초에 발화해 1개만 충족합니다. JSON의 `candidates[].comparison`에는 각 후보의 일반 `compare` 보고서가 들어가고, JUnit에는 어느 후보의 검사가 실패했는지 표시됩니다.

Markdown 보고서는 후보별 첫 차단 체크포인트와 첫 차단 타이밍 검사를 따로 표시합니다. 타이밍 항목에는 해당 fixture, 알람, 그룹, 설정한 한계와 관측값이 함께 나옵니다.

자기 룰을 비교할 때는 `--candidate 이름 파일`을 후보마다 지정합니다. 예를 들어 한 후보가 recording rule과 alert rule을 함께 사용한다면 `--candidate tuned recording.yml --candidate tuned alert.yml`로 두 파일을 묶습니다. 기준 룰도 파일이 여러 개면 `--before`를 반복합니다. Kubernetes `PrometheusRule`에는 `--rule-format kubernetes`를 사용합니다. 여러 fixture의 발화 조건은 `--timeline-policy`로 지정할 수 있습니다.

CI에서 보관한 `working-inputs.zip`과 `review.json`이 있다면 같은 명령에 `--fixture-inputs-archive working-inputs.zip --fixture-inputs-manifest review.json`을 추가합니다. fixture·캡처 요약·타이밍 정책 인자는 CI에 기록된 경로와 순서로 지정합니다. CLI는 ZIP에서 입력을 읽고 해시를 검증하므로, 원래 작업 디렉터리를 복원하지 않고도 새 후보 룰을 검사할 수 있습니다. [CI 입력 보관 방법](ci.md#ci에서-생성한-입력까지-보관하기)

작업 트리에서 `--fixture-inputs-sha256 record --json-report candidates.json`으로 비교했다면 `pack-inputs candidates.json --output working-inputs.zip`으로 그 입력을 보관할 수 있습니다.

기본값 `--gate strict`에서는 모든 후보가 체크포인트와 지정한 타이밍 및 경보 이름 검사를 통과하면 `0`입니다. 한 후보가 조건을 어겨도 나머지 후보를 평가하고 전체 결과와 종료 코드 `1`을 반환합니다. `--gate regressions`에서는 체크포인트 중 새로 실패한 항목을 판정에 사용합니다. 잘못된 입력이나 룰 실행 오류는 `2`로 종료합니다.

### 같은 룰에서 경보 유지 시간 비교

한 경보의 `keep_firing_for`만 바꾸어 검사할 때는 기준 룰 파일 한 벌이면 됩니다. 다음 예제는 결제 큐 장애의 동일한 시계열을 네 번의 후보 검사에 사용합니다. 원본 룰은 보존되며, 재생에 사용한 값과 각 후보의 결과가 보고서에 남습니다.

```sh
python3 -m pip install 'incident-to-promtool[sweep] @ https://github.com/cynkai/incident-to-promtool/archive/refs/tags/v0.25.0.zip'
incident-to-promtool demo --flapping --output-dir queue-sweep
cd queue-sweep
incident-to-promtool compare-candidates queue.test.yml --capture-summary capture.json \
  --before baseline.rules.yml --vary-alert PaymentQueueBacklog \
  --keep-firing-for 0s --keep-firing-for 1m --keep-firing-for 2m --keep-firing-for 4m \
  --timeline-end 12m --timeline-fire-by 2m --timeline-resolve-by 9m --timeline-max-refires 0 \
  --json-report sweep.json --junit-report sweep.xml
```

| 검사한 값 | 재발화 | 최종 해제 | 결과 |
| --- | --- | ---: | --- |
| `0s` | 5분에 1회 | 7분 | 재발화 한도 초과 |
| `1m` | 0회 | 8분 | 통과 |
| `2m` | 0회 | 9분 | 통과 |
| `4m` | 0회 | 11분 | 해제 기한 초과 |

네 후보 모두 2분에 발화하고 체크포인트 3개를 통과합니다. Markdown과 JSON의 `sweep.passing_values`는 지정한 모든 검사를 통과한 값(`1m`, `2m`)을 입력 순서로 보여줍니다. 후보 두 개가 실패했으므로 비교 명령의 종료 코드는 `1`입니다. 여기에 `--keep-firing-for 2m1ms`를 추가하면 해제가 9분에서 다음 평가 시점인 10분으로 넘어갑니다. 여러 장애의 fixture를 한꺼번에 지정하면 각 후보가 모든 fixture에서 선택한 조건을 충족해야 통과합니다.

자기 룰을 검사할 때는 fixture와 `--before` 경로를 바꾸고 `--vary-alert`에 정확한 경보 이름을 넣으세요. 의존 룰 파일은 `--before`를 반복해 추가합니다. 대상 경보는 전체 기준 룰에서 한 번만 정의돼 있어야 합니다. Kubernetes 매니페스트에는 `--rule-format kubernetes`를 지정합니다. `--timeline-end` 등 개별 타이밍 조건은 기본으로 `--vary-alert`의 경보를 검사하며, 다른 경보에 미치는 영향은 `--timeline-alertname`으로 선택할 수 있습니다. `1m`과 `60s`처럼 표기가 달라도 시간이 같은 후보를 함께 넣으면 입력 오류(`2`)입니다.

두 장애를 함께 비교하려면 `incident-to-promtool demo --sweep --output-dir two-incidents`를 실행하세요. 두 번째 장애에서는 큐가 정상화된 뒤 경보가 4분까지 해제돼야 합니다. `1m`은 정확히 4분에 해제되고 `2m`은 5분에 해제돼, 기본 후보 네 개 중 **두 기록을 모두 통과하는 값은 `1m`**입니다. GitHub의 **Payment replay demo → Run workflow → sweep**에서도 같은 예제를 실행할 수 있습니다. `keep_firing_for_values`에 공백으로 구분한 값을 입력해 후보를 바꿀 수 있습니다. [두 장애의 정책](../../demo/recovery/sweep.policy.json) · [GitHub에서 실행](https://github.com/cynkai/incident-to-promtool/actions/workflows/payment-demo.yml)

데모는 비교를 완료하면 성공하며, 실패한 후보도 실행 요약과 `payment-queue-sweep` 아티팩트에 남깁니다. 아티팩트를 푼 디렉터리에서는 아래 명령으로 같은 비교를 다시 실행할 수 있습니다.

```sh
incident-to-promtool compare-candidates queue.test.yml recovery.test.yml --before baseline.rules.yml \
  --capture-summary capture.json --capture-summary recovery.capture.json --timeline-policy sweep.policy.json \
  --vary-alert PaymentQueueBacklog --keep-firing-for 0s --keep-firing-for 1m \
  --keep-firing-for 2m --keep-firing-for 4m
```

### 경보 발화와 유지 시간을 함께 비교

`for`는 조건이 참인 채로 얼마 동안 지속되어야 발화하는지 정합니다. `keep_firing_for`는 조건이 거짓이 된 뒤에도 경보를 얼마나 유지할지 정합니다. 두 설정을 함께 검사하려면 각각의 후보 값을 반복해서 지정하세요. [경보 유지 시간 데모](../alert-rules.md#try-your-own-alert-hold-times)를 실행한 위치에서 다음 명령으로 저장한 입력을 다시 검사할 수 있습니다.

```sh
cd queue-review
incident-to-promtool compare-candidates queue.test.yml recovery.test.yml spike.test.yml \
  --capture-summary capture.json --capture-summary recovery.capture.json --capture-summary spike.capture.json \
  --before baseline.rules.yml --vary-alert PaymentQueueBacklog --timeline-policy sweep.policy.json \
  --for 0s --for 1m --for 2m --keep-firing-for 0s --keep-firing-for 1m --keep-firing-for 2m
```

이 예제는 큐가 잠깐 줄었다 다시 차는 장애, 정상화 뒤 큐가 낮게 유지되는 장애, 평가 한 번 만에 사라지는 급증을 재생합니다. 기준 룰을 한 번 실행한 뒤 후보 9개를 검사합니다. **`for: 1m`, `keep_firing_for: 1m`** 조합만 세 기록의 조건을 모두 충족합니다. Markdown 첫 표에서 통과한 조합을 찾고, 아래 표에서 실패한 체크포인트와 실제 발화·해제 시간을 확인할 수 있습니다.

두 옵션을 함께 쓰면 JSON의 `sweep.passing_combinations`에 통과한 값 쌍이 들어갑니다. 한 옵션만 쓰면 `sweep.passing_values`에 그 필드의 통과 값이 들어갑니다. GitHub의 **Payment replay demo → Run workflow → sweep**에서 같은 세 장애를 실행하려면 `for_values`와 `keep_firing_for_values`에 각각 `0s 1m 2m`를 입력하세요.

### 통과한 룰을 YAML로 가져오기

`compare-candidates`에 `--export-passing passing-rules.zip`을 추가하면 지정한 조건을 통과한 각 후보의 룰 파일을 저장합니다. 일부 후보가 실패해 비교의 종료 코드가 `1`이어도 통과한 후보는 ZIP에 남습니다. 전부 실패하면 후보 목록은 비어 있습니다. `--gate regressions`를 사용한 경우에는 기존 체크포인트 실패가 남아 있어도 새 실패가 없고 지정한 타이밍 및 경보 이름 검사를 통과한 후보가 포함됩니다.

아래 명령은 `queue-review/`에서 실행합니다. 후보가 하나면 이름을 생략할 수 있습니다.

```sh
incident-to-promtool export-candidate passing-rules.zip --list
incident-to-promtool export-candidate passing-rules.zip \
  --candidate 'for=1m, keep_firing_for=1m' --output-dir selected
incident-to-promtool compare queue.test.yml recovery.test.yml spike.test.yml \
  --before baseline.rules.yml --after selected/rules-1.yml \
  --capture-summary capture.json --capture-summary recovery.capture.json --capture-summary spike.capture.json \
  --timeline-policy sweep.policy.json
```

이름으로 지정한 후보(`--candidate`)도 같은 방식으로 보관할 수 있습니다. 꺼낸 파일은 평가에 사용한 순서대로 `rules-1.yml`, `rules-2.yml`처럼 저장됩니다. Kubernetes `PrometheusRule`을 입력했다면 결과는 `promtool`이 검사한 네이티브 Prometheus 룰 형식입니다. CLI는 선택한 룰 파일마다 ZIP에 기록된 SHA-256을 확인한 뒤 새 디렉터리에 저장합니다.

**검토자에게 통과 근거까지 전달하려면** 비교 시 `--export-passing passing-rules.zip --include-evidence`를 지정하세요. ZIP에 선택한 후보별로 원래 Markdown·JSON 보고서가 들어갑니다. 보고서에는 fixture 경로, 체크포인트 결과, 실행 시 지정한 타이밍 조건과 측정값이 담깁니다. 기존 실패를 허용하는 `regressions` 게이트에서는 남아 있는 실패의 진단과 레이블도 함께 전달됩니다.

```sh
incident-to-promtool export-candidate passing-rules.zip --explain
incident-to-promtool export-candidate passing-rules.zip --explain --format json
incident-to-promtool export-candidate passing-rules.zip --output-dir review-copy --include-evidence
```

`--explain`은 선택한 룰과 요청한 보고서의 SHA-256을 확인하고 저장된 결과를 출력합니다. 원본 장애 기록이나 `promtool`이 없는 곳에서도 사용할 수 있습니다. `review-copy/`에는 룰과 함께 `review.md`, `review.json`이 저장됩니다. 기존 룰 전용 ZIP(v1)은 목록 조회와 YAML 추출을 지원합니다. `--include-evidence`를 추가하면 보고서도 저장됩니다.

### 통과한 후보를 새 장애에서 재검사

`compare-candidates --from-passing ZIP`은 ZIP에 보관된 후보를 새 fixture와 이번 실행의 조건으로 검사합니다. `--before`에는 현재 기준 룰을 지정합니다. 룰 전용 ZIP(v1), 판정 보고서를 담은 ZIP(v2), 기준 룰까지 보관한 ZIP(v3)을 모두 읽습니다. 이전 실행의 타이밍 제한을 이번 장애에서도 쓰려면 `--timeline-policy` 또는 개별 타이밍 조건을 지정하세요. 기본 체크포인트 게이트는 `strict`입니다.

다음 예제는 `demo --holdout`이 저장한 `queue-holdout/`에서 실행합니다. 첫 두 장애에서 통과한 후보 중 하나를 골라 짧은 급증에 대해 다시 검사하고, 새 판정 근거를 보관합니다.

```sh
incident-to-promtool compare-candidates spike.test.yml --capture-summary spike.capture.json \
  --before baseline.rules.yml --from-passing training-passing.zip \
  --select-candidate 'for=1m, keep_firing_for=1m' \
  --json-report spike-review.json --export-passing spike-passing.zip --include-evidence
incident-to-promtool export-candidate spike-passing.zip --explain
```

`--select-candidate`를 생략하면 모든 후보를 보관 순서로 검사합니다. `--export-passing`은 이번 검사에서 통과한 후보만 새 ZIP에 저장합니다. 위 `spike-passing.zip`의 보고서는 급증 사례의 체크포인트 3개를 다루며, 앞선 두 장애의 측정값은 `training-passing.zip`에서 볼 수 있습니다.

### 같은 룰이 여러 장애에서 통과한 근거 확인

룰을 채택하기 전, 보고서가 든 두 ZIP만으로 각 실행의 체크포인트와 타이밍 조건을 한 번에 읽을 수 있습니다. 위 예제의 두 ZIP이 있는 디렉터리에서 실행하세요.

```sh
incident-to-promtool export-candidate spike-passing.zip --explain --also-passed training-passing.zip
```

마지막 ZIP에 후보가 여럿이면 `--candidate 'NAME'`으로 고르세요. `--also-passed`를 반복하면 입력한 순서대로 앞선 실행을 표시하고 마지막에 기본 인수로 준 ZIP을 표시합니다. 모든 ZIP에서 같은 이름의 후보와 룰 파일의 내용·순서가 일치해야 합니다. 동일한 fixture 바이트가 여러 실행에 쓰였으면 보고서에 중복이 표시됩니다. fixture 해시가 없어 중복 여부를 판단할 수 없는 경우도 구분합니다. `--format json`에는 실행별 원본 비교 결과가 들어갑니다. [결제 큐 예제 보고서](../../demo/recovery/winner-review.md)

### 시험한 기준 룰과 후보의 YAML 비교

`compare-candidates` 실행 시 `--export-passing FILE.zip --include-baseline`을 지정하면 그 실행의 기준 룰을 ZIP에 보관합니다. 보고서도 보관하려면 `--include-evidence`를 함께 쓰세요. 아래 명령은 `demo --holdout`의 최종 ZIP에서 기준 룰과 우승 후보의 SHA-256을 검증한 뒤 패치를 출력합니다. [실제 패치](../../demo/recovery/winner.patch)

```sh
incident-to-promtool export-candidate holdout-passing.zip --diff
```

현재 운영 설정과 비교하려면 `--against current.rules.yml`을 추가하세요. 이 방식은 이전 ZIP(v1·v2)에서도 동작합니다. 기본 입력은 네이티브 Prometheus 룰이며, 렌더링된 매니페스트에는 `--rule-format kubernetes`를 지정합니다. 파일이 여러 개면 평가 순서대로 `--against`를 반복하세요. 패치의 `rules-1.yml`, `rules-2.yml`은 각 순서의 네이티브 룰 파일에 대응합니다. 후보가 여러 개면 `--candidate 'NAME'`으로 선택하고, 비교한 내용이 같으면 빈 패치가 출력됩니다.

### 패치 전후에 로컬 룰의 상태 확인

패치 직전에는 `--expect baseline`으로 현재 파일이 실제 검증에 사용한 기준 룰과 같은지 확인하세요. 적용한 뒤에는 같은 파일에 `--expect candidate`를 지정하면 통과한 후보의 바이트와 대조합니다. 기준 룰을 담은 ZIP(v3)과 로컬 파일만 필요합니다.

```sh
incident-to-promtool export-candidate holdout-passing.zip --check-current \
  --against current.rules.yml --expect baseline --format json
```

기댓값을 생략하면 기준 룰과 후보 중 어느 한쪽 전체와 일치할 때 통과합니다. 파일 여러 개 중 일부만 후보로 바뀌면 `partial`, 어느 쪽에도 없는 변경이 한 곳이라도 있으면 `drifted`입니다. 네이티브 파일에서는 주석만 달라져도 감지합니다. 종료 코드 `0`은 일치, `1`은 판정이 완료된 불일치, `2`는 입력 오류입니다. [GitHub Actions에서 적용 전후 검사하기](../alert-rules.md#check-the-rules-before-and-after-a-change)

## JSON 리포트

자동화에서 비교 결과를 읽으려면 `--json-report`를 추가합니다. JSON 출력은 새 경로를 지정합니다. 종료 코드 `0`과 `1`에서 JSON이 기록되고, 입력이나 실행 오류(`2`)가 발생하면 JSON 파일은 생성되지 않습니다.

```sh
python3 incident_to_promtool.py compare demo/generated/after.test.yml \
  --before demo/before.rules.yml --after demo/after.rules.yml \
  --json-report demo/generated/review.json > demo/generated/review.md
```

- `schema_version`은 `1`입니다. `gate`에는 체크포인트 검사 모드 `mode`와 통과 여부 `passed`가 들어갑니다.
- `--alert-coverage`를 지정하면 `alert_coverage`에 모드 `mode`, 통과 여부 `passed`, 경보 이름별 결과 `checks`가 기록됩니다. 각 이름의 후보 룰 수, 체크포인트 수, 발화를 기대하는 체크포인트 수를 확인할 수 있습니다.
- `commits`는 Git 비교의 `{before, after}` 커밋 ID이며 파일 경로로 비교할 때는 `null`입니다.
- `summary`에는 `before`와 `after`의 `{matched, total}` 및 `newly_failed`, `fixed`, `still_failing` 건수가 들어갑니다.
- `fixtures`는 `path`, `before`, `after`, `changes`를 담은 배열입니다. 각 `changes` 항목은 `group`(1부터 시작), `alertname`, `offset_ms`(테스트 시작 기준), `change`, `before_diagnostic`, `after_diagnostic`를 포함합니다. `change`는 `newly_failed`, `fixed`, `still_failing` 중 하나이며, 해당 버전에서 조건을 충족한 경우 진단값은 `null`입니다.
- `--fixture-ref`를 지정하면 최상위 `fixture_commit`에 테스트 파일을 읽은 커밋 ID를 기록합니다. 각 `fixtures` 항목은 커밋에서 읽었거나 캡처 요약으로 검증했을 때 `sha256`을 포함합니다. 캡처 요약으로 검증한 경우 `capture_summary`에 요약 경로를 기록합니다.
- `--before-rule-file`과 `--after-rule-file`을 사용하면 최상위 `rule_files`의 `before`와 `after` 배열에 기준 커밋과 수정 커밋의 룰 경로 목록을 기록합니다.

## JUnit XML 리포트

`compare`와 `compare-bundle`에서 `--junit-report PATH`로 JUnit XML을 저장합니다. 출력에는 새 경로를 지정합니다. `--json-report`를 함께 사용할 때는 두 리포트에 서로 다른 경로를 사용합니다. 리포트는 비교가 완료되는 종료 코드 `0`과 `1`에서만 생성됩니다.

```sh
python3 incident_to_promtool.py compare demo/generated/after.test.yml \
  --before demo/before.rules.yml --after demo/after.rules.yml \
  --json-report demo/generated/payment-review.json \
  --junit-report demo/generated/payment-review.xml
```

테스트 파일마다 스위트 하나, 검사 시점마다 테스트 케이스 하나를 기록합니다. `strict`에서는 수정 룰의 모든 불일치가 실패이고, `regressions`에서는 새로 발생한 불일치가 실패입니다. 다시 통과한 검사와 `regressions`에서 허용한 기존 실패의 진단은 `system-out`에 기록합니다.

`--alert-coverage`를 지정하면 `Alert rule coverage` 스위트에 검사 대상 경보 이름별로 테스트 케이스 하나가 추가됩니다.

## Git 커밋으로 비교

두 Git ref를 지정하면 현재 체크아웃을 유지한 채 각 커밋에서 룰을 읽습니다. Markdown 리포트에는 확정된 두 커밋 ID가 들어가며 종료 코드는 파일 경로로 비교할 때와 같습니다.

```sh
python3 incident_to_promtool.py compare \
  tests/fixtures/payment.test.yml tests/fixtures/checkout.test.yml \
  --before-ref "$BASE_SHA" --after-ref "$HEAD_SHA" \
  --rule-file prometheus/payment.rules.yml \
  --rule-file prometheus/checkout.rules.yml > review.md
```

`--repo`를 생략하면 현재 디렉터리의 Git 저장소를 사용합니다. `--rule-file`에는 두 커밋에 모두 있는 일반 파일의 경로를 저장소 루트 기준으로 지정합니다. 경로 구분자는 `/`입니다. 의존 룰 파일은 `--rule-file`을 반복해서 추가하세요. `--promtool`로 실행 파일을 지정할 수 있습니다.

PR의 기준 커밋에 있는 기대 동작으로 비교하려면 `--fixture-ref 'HEAD^1'`을 추가할 수 있습니다. 이 경우 작업 트리에서 파일을 수정했거나 그 경로에 파일이 없어도 지정한 커밋에서 테스트 파일과 선택한 캡처 요약을 읽습니다. 두 파일의 경로는 모두 저장소 루트 기준입니다.

```sh
python3 incident_to_promtool.py compare tests/fixtures/payment.test.yml \
  --before-ref 'HEAD^1' --after-ref HEAD --rule-file prometheus/payment.rules.yml \
  --fixture-ref 'HEAD^1' --capture-summary tests/fixtures/payment.capture.json
```

룰 파일의 이름을 바꾸거나 여러 파일을 분할·병합하는 경우에는 `--before-rule-file`과 `--after-rule-file`로 각 커밋의 경로를 지정합니다. `--before-ref`와 `--after-ref` 및 양쪽 경로 목록을 모두 제공하며, 경로는 저장소 루트 기준입니다. 공통 경로(`--rule-file`), 커밋별 경로, 로컬 파일(`--before`, `--after`) 중 한 방식을 선택합니다. `--rule-format kubernetes`는 두 커밋의 룰에 적용합니다.

```sh
python3 incident_to_promtool.py compare tests/fixtures/payment.test.yml \
  --before-ref 'HEAD^1' --after-ref HEAD --fixture-ref 'HEAD^1' \
  --before-rule-file prometheus/payment.rules.yml \
  --after-rule-file prometheus/payment/alerts.yml \
  --after-rule-file prometheus/payment/recording.yml \
  --json-report review-split.json
```
