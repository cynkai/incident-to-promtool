# 장애 기록으로 promtool 테스트 만들기

- [ZIP 하나로 장애 재현하기](#zip-하나로-장애-재현하기)
- [공유 전 라벨 값 가리기](#공유-전-라벨-값-가리기)
- [Prometheus에서 직접 기록하기](#prometheus에서-직접-기록하기)
- [기록 범위와 조건 정하기](#기록-범위와-조건-정하기)

[CLI를 설치](../record.md#install-the-cli-from-github)하고 [예제 ZIP](https://github.com/cynkai/incident-to-promtool/archive/refs/tags/demo-record-v0.25.0.zip)을 푼 폴더나 저장소의 `demo/record/`에서 실행하세요. 저장해 둔 Prometheus 응답과 기준 룰만 있으면 됩니다.

```sh
incident-to-promtool record --matrix incident.matrix.json --rule-file before.rules.yml \
  --alertname QueueBacklog --output second.test.yml --summary-format json > second.json
```

`record`가 첫 표본부터 마지막 표본까지 각 평가 시점의 기댓값을 채우고 `promtool`로 검증한 뒤 저장합니다. 생성된 파일은 [예제 테스트](../../demo/record/queue.test.yml)와 바이트 단위로 같습니다. Python 없이 결과만 확인하려면 `promtool test rules queue.test.yml`을 실행하세요.

```sh
incident-to-promtool compare second.test.yml --capture-summary second.json \
  --before before.rules.yml --after after.rules.yml
```

큐 크기의 2분 평균으로 파드를 고르는 기준 룰은 **6개 시점을 모두 통과**합니다. 순간값을 쓰면 **2분과 3분**에 발화 대상이 달라져 **4개만 통과**하고 `compare`가 종료 코드 `1`을 반환합니다. [차트](../../demo/record/timeline.svg) · [비교 보고서](../../demo/record/review.md) · [직접 고른 네 시점에서 차이를 놓친 이유](timeline.md#장애-전체의-고유-경보-인스턴스-수-제한)

설치한 CLI로 아래 명령을 실행하면 같은 예제와 보고서를 오프라인에서 만들 수 있습니다.

```sh
incident-to-promtool demo --record --output-dir recorded
cd recorded
promtool test rules queue.test.yml
```

Linux x64의 저장소 루트에서는 `bash scripts/demo.sh --record --output-dir recorded`로 재생할 수 있습니다. Python 3.10 이상이 필요하고, `promtool`이 없으면 스크립트가 내려받아 검증합니다. 포크에서는 **Actions → Payment replay demo → Run workflow → record**를 선택해 `payment-queue-record`를 내려받으세요.

## ZIP 하나로 장애 재현하기

테스트 파일을 옮기거나 기준 룰을 수정한 뒤에도 기록 당시의 룰을 재생하려면 `record`에서 `--output` 대신 `--bundle`을 사용하세요. 앞의 예제 폴더에서 실행합니다.

```sh
incident-to-promtool record --matrix incident.matrix.json --rule-file before.rules.yml \
  --alertname QueueBacklog --bundle my-incident.zip
incident-to-promtool verify-bundle my-incident.zip --replay
incident-to-promtool compare-bundle my-incident.zip --after after.rules.yml
```

동료는 CLI와 `promtool`만 설치하면 받은 ZIP을 풀지 않고도 기준 룰을 재생할 수 있습니다. 두 번째 명령은 매니페스트의 해시를 모두 확인한 뒤 ZIP에 담긴 룰로 테스트를 실행합니다. 기준 룰은 **6개 시점을 모두 통과**합니다. 마지막 명령은 같은 표본으로 수정 룰을 비교합니다. 수정 룰은 **4개만 통과**하므로 종료 코드는 `1`입니다.

첫 단계를 건너뛰려면 두 번째와 세 번째 명령에서 `my-incident.zip` 대신 [예제 ZIP](https://github.com/cynkai/incident-to-promtool/archive/refs/tags/demo-record-v0.25.0.zip) 안의 `recording.zip`을 사용하세요. 포크에서 **Actions → Payment replay demo → Run workflow → portable**을 선택하면 `payment-queue-portable`에도 같은 예제가 들어 있습니다.

[번들](bundles.md)에는 룰 파일 전체와 원본 표본, 테스트의 라벨과 주석이 들어갑니다. 공유 전에는 민감한 값이 있는지 확인하세요. 해시는 내부 파일의 일치 여부만 확인하므로 재생 전에는 출처를 별도로 확인하세요.

## 공유 전 라벨 값 가리기

실제 파드 이름을 `masked-0001` 같은 별칭으로 바꿔도 같은 문제를 재현할 수 있습니다. [예제 ZIP](https://github.com/cynkai/incident-to-promtool/archive/refs/tags/demo-record-v0.25.0.zip)을 푼 폴더에서 실행하세요. 앞 단계에서 만든 파일을 쓰려면 `recording.zip`을 `my-incident.zip`으로 바꾸세요.

```sh
incident-to-promtool redact-bundle recording.zip --list-labels
incident-to-promtool redact-bundle recording.zip --label pod --output shared.zip
incident-to-promtool compare-bundle shared.zip --after after.rules.yml
```

값을 가려도 기준 룰은 **6개 시점을 모두 통과**합니다. 마지막 명령은 수정 룰이 **2분과 3분**에 다른 파드를 고르는 문제를 그대로 잡아냅니다. **4개만 통과**하므로 종료 코드는 `1`입니다.

- `--list-labels`는 `promtool` 없이 라벨 이름과 개수, 룰 파일 수, 주석 수, 외부 URL 포함 여부를 보여 줍니다. 실제 값은 출력하지 않습니다. 예제의 시계열 3개와 예상 경보 4개에는 서로 다른 `pod` 값이 총 3개 있습니다.
- 여러 라벨을 가리려면 `--label`을 반복하세요. 입력 시계열, 예상 경보, 외부 라벨에서 선택한 값이 같으면 같은 별칭을 씁니다. 빈 값은 유지합니다. 펼쳐진 주석에 그대로 들어간 값도 바꿉니다. ZIP에는 대응표를 저장하지 않습니다. `__name__`과 `alertname`은 예약어입니다.
- 새 ZIP을 저장하기 전에 해시를 모두 확인하고 원본과 라벨을 가린 테스트를 각각 `promtool`로 재생합니다. 실행 파일은 `--promtool PATH`로 지정합니다. 두 `redact-bundle` 명령 모두 `--format json`을 지원하며, 저장 결과에는 새 ZIP의 SHA-256도 포함됩니다.

`redact-bundle`은 성공하면 `0`으로 종료합니다. 출력 파일이 이미 있거나 지정한 라벨이 없거나 값이 모두 비었거나 재생 결과가 다르면 새 ZIP을 만들지 않고 `1`로 종료합니다. 선택한 값이 룰, 메타데이터, 다른 라벨이나 외부 URL에 남아 있어도 마찬가지입니다. 이 예제에서 `service`를 가리려고 하면 해당 값이 룰 그룹 이름에도 들어 있어 중단됩니다. 입력 형식이나 실행 오류는 `2`입니다.

**공유 전에 `shared.zip`을 검토하세요.** 같은 입력에는 같은 별칭을 사용합니다. 룰 파일 전체와 표본 값, 시각, 나머지 라벨, URL은 그대로 남습니다. 주석 등에는 인코딩하거나 가공한 식별자가 남아 있을 수 있습니다.

예제에는 `masked.zip`과 보고서가 들어 있습니다. 포크에서는 **Payment replay demo → Run workflow → redact**를 선택해 `payment-queue-redact`를 내려받으세요.

## Prometheus에서 직접 기록하기

서버 주소와 룰 파일, 경보 이름, 메트릭 선택자를 서비스에 맞게 바꾸고 서버에 해당 표본이 남아 있는 기간을 지정하세요. 운영 룰의 평가 간격에 맞추고 범위 쿼리와 `for` 조건에 필요한 만큼 장애 전 표본도 포함하세요.

```sh
incident-to-promtool record --prometheus-url http://localhost:9090 \
  --start 2025-01-01T00:00:00Z --end 2025-01-01T00:05:00Z --evaluation-interval 1m \
  --rule-file before.rules.yml --alertname QueueBacklog --selector queue --output live.test.yml
```

원본 메트릭 선택자마다 `--selector`를 반복하세요. [planner 추가 패키지](../record.md#record-directly-from-prometheus)를 설치한 뒤 `--selector queue`를 `--auto-selectors`로 바꾸면 경보와 관련 기록 룰의 PromQL 식을 해당 서버의 `/api/v1/parse_query`로 보내 필요한 선택자를 찾습니다. 관련 룰 파일을 모두 지정하세요. 동적 메트릭 이름, 템플릿 내부 쿼리, 후보 룰에만 필요한 메트릭은 선택자를 직접 지정하세요. [선택자 분석 범위](capture.md#캡처할-시계열-계획) · [Prometheus 인증](capture.md#prometheus-인증)

## 기록 범위와 조건 정하기

- 설정 파일 없이 실행하려면 `--rule-file`을 하나 이상 지정하세요. `--alertname`을 반복하면 여러 경보를 선택할 수 있고 각각 한 번 이상 발화해야 합니다. [review 추가 패키지](../alert-rules.md#catch-a-renamed-alert)를 설치하면 `--all-alerts`로 전체 경보를 선택하거나 `--allow-silent`로 룰이 존재하는지 확인한 뒤 조용한 구간도 기록할 수 있습니다.
- `/api/v1/query`에 범위 선택자를 보내 얻은 원본 응답마다 `--matrix`를 반복하세요. 설정 파일 없이 실행할 때는 `--matrix -`로 표준 입력에서 JSON 응답 하나를 읽을 수 있습니다. 파일 입력과 함께 써도 됩니다.
- 기본 구간은 모든 입력에서 가장 이른 표본부터 가장 늦은 표본까지입니다. 표본 시각이 하나뿐이거나 구간을 직접 정할 때, 서버에서 조회할 때는 시간대가 포함된 `--start`와 `--end`를 함께 지정하세요.
- `--evaluation-interval`의 기본값은 `1m`, `--sample-interval`은 `auto`입니다. 기본 설정은 표본 시각을 보존하고 빈칸을 채우지 않습니다. 시작부터 종료 시각 이내의 마지막 평가까지 기록하며 기존 조건을 포함해 경보 이름과 시점의 조합은 최대 1만 개입니다.
- 기존 `expectations`를 유지하거나 외부 라벨 또는 [그룹 평가 순서](../alert-rules.md#replay-rule-group-order)를 지정하려면 `record record.json`처럼 [설정 파일](../../demo/record/record.json)을 사용하세요. 이때 구간과 간격, 선택자는 설정 파일에만 지정합니다. 기존 조건은 모두 검증하고 테스트에 유지합니다.

[`second.json`의 캡처 요약](capture.md#캡처-요약-json)에서 `recording.alerts`는 발화 상태였던 평가 횟수와 처음·마지막 시각을, `recording.rule_files`는 기준 룰 파일별 경로와 SHA-256 해시를 보여 줍니다. 기준 룰이 의도대로 동작했는지 검토하고, 공유 전에는 표본과 라벨, 펼쳐진 주석에 민감한 값이 있는지 확인하세요.
