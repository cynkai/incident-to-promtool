# 결제 장애 예제 실행

설치한 CLI에서 `incident-to-promtool demo --output-dir payment-demo`를 실행하면 합성 결제 장애에서 `PaymentErrorsHigh`가 언제 발화하는지 볼 수 있습니다. 필요한 시계열과 룰은 패키지에 들어 있습니다. 재생 시작부터 10분 동안 기준 룰(`for: 6m`)은 기대 동작 두 개 중 하나를 충족하고 `9m30s`에 처음 발화합니다. 기본 후보(`for: 2m`)는 두 개 모두 충족하고 `5m30s`에 발화해 `7m` 기한을 지킵니다. [CLI 설치](../record.md#install-the-cli-from-github)

이 룰의 평가 간격은 30초입니다. 아래 첫 번째 후보는 정확히 `7m`에 발화합니다. 대기 시간을 1초 늘린 두 번째 후보는 다음 평가 시점인 `7m30s`에 발화해 종료 코드 `1`과 실패 보고서를 남깁니다.

```sh
incident-to-promtool demo --candidate-for 3m30s --output-dir payment-on-time
incident-to-promtool demo --candidate-for 3m31s --output-dir payment-late
```

각 출력 디렉터리는 새 경로여야 합니다. 안에는 시나리오와 시계열 원본(`demo.json`, `incident.matrix.json`), 두 룰(`before.rules.yml`, `after.rules.yml`), 테스트와 캡처 요약(`payment.test.yml`, `capture.json`), 결과(`review.md`, `review.json`, `review.xml`)가 저장됩니다. `after.rules.yml`을 수정한 뒤 같은 입력과 발화 기한으로 다시 검사할 수 있습니다. 실행 파일을 직접 지정하려면 `--promtool /경로/promtool`을 추가하세요.

```sh
cd payment-late
incident-to-promtool compare payment.test.yml --capture-summary capture.json \
  --before before.rules.yml --after after.rules.yml \
  --timeline-alertname PaymentErrorsHigh --timeline-end 10m --timeline-fire-by 7m
```

## 저장소에서 예제 실행

저장소 루트에서 `bash scripts/demo.sh`로 데모를 실행하거나 아래 단계를 차례로 실행할 수 있습니다. 수동 실행에는 Python 3.10 이상과 `promtool` 3.9 이상이 필요합니다. 예제는 `alarm-study`의 결제 장애에서 착안한 합성 데이터입니다. [alarm-study](https://github.com/cynkai/alarm-study)

```sh
mkdir -p demo/generated
python3 incident_to_promtool.py demo/demo.json \
  --matrix demo/incident.matrix.json --rule-file demo/before.rules.yml \
  --output demo/generated/before.test.yml
promtool test rules demo/generated/before.test.yml
# FAIL — 장애 시작 5분 시점에 PaymentErrorsHigh가 아직 발화하지 않음

python3 incident_to_promtool.py demo/demo.json \
  --matrix demo/incident.matrix.json --output demo/generated/after.test.yml
promtool test rules demo/generated/after.test.yml
# SUCCESS — 장애 이전에는 조용하고, 시작 5분 시점에는 발화 중
```

`for`를 6분에서 2분으로 바꾸면 이 데이터에서 최초 발화가 장애 시작 후 7분 30초에서 3분 30초로 앞당겨집니다. 다시 생성할 때는 새 출력 경로를 사용하세요.

## 발화 기한 예제

```sh
bash scripts/demo.sh --timing
```

저장소에 있는 `demo/timing.incident.json`과 `demo/timing.policy.json`을 사용해, 같은 합성 결제 시계열에서 두 후보를 원래 룰과 각각 비교합니다. 두 후보 모두 체크포인트 `2/2`를 충족하고 기준 대비 지연 허용치 `0s`를 통과합니다. 원래 룰은 테스트 시작 `9m30s`에 발화해 `7m` 기한을 넘깁니다. 수정 룰은 `5m30s`에 발화해 기한을 충족합니다.

스크립트는 두 결과를 재현하면 `0`으로 종료하며 표준 출력에 두 비교를 담은 Markdown 요약을 남깁니다. 같은 파일로 수정 룰의 전체 Markdown과 JSON을 보려면 아래 명령을 실행합니다. [발화 지연 정책](ci.md#발화-지연-정책)

```sh
mkdir -p demo/generated
python3 incident_to_promtool.py demo/timing.incident.json \
  --matrix demo/incident.matrix.json --output demo/generated/payment-timing.test.yml
python3 incident_to_promtool.py compare demo/generated/payment-timing.test.yml \
  --before demo/before.rules.yml --after demo/after.rules.yml \
  --timeline-policy demo/timing.policy.json --json-report demo/generated/timing-review.json
```

## 번들 표본 검사 예제

```sh
bash scripts/demo.sh --coverage
```

두 결제 번들 모두 `payment_http_requests_total`을 요구하며 수정 룰은 체크포인트 `4/4`를 충족합니다. `complete.zip`은 최대 공백이 `30s`로 `30s` 제한을 충족합니다. `sparse.zip`에서는 표본 하나가 빠져 2025년 1월 1일 UTC 00:00:30부터 00:01:30까지 표본 간격이 `60s`로 벌어집니다. 허용 한도는 `45s`입니다. 스크립트는 이 결과를 확인하면 `0`으로 종료합니다. [번들별 표본 검사 정책](bundles.md#번들별-표본-검사-정책)

`--output-dir`에 새 디렉터리를 지정하면 `complete.zip`, `sparse.zip`, `coverage.policy.json`, `candidate.rules.yml`과 리포트 `review.md`, `review.json`, `review.xml`을 저장합니다.

```sh
bash scripts/demo.sh --coverage --output-dir ./coverage-example
```

내보낸 ZIP의 해시와 원본 표본 정책은 Python CLI로 한 번에 검사할 수 있습니다. [번들 일괄 검증](bundles.md#여러-번들-검증)

설치한 CLI와 `PATH`에 있는 `promtool`로 내보낸 파일을 오프라인에서 다시 실행할 수 있습니다. 아래 `compare-bundle`은 `sparse.zip`의 간격 검사 실패를 보고하고 `1`로 종료합니다. [CLI 설치](../record.md#install-the-cli-from-github)

```sh
cd coverage-example
incident-to-promtool compare-bundle complete.zip sparse.zip \
  --after candidate.rules.yml --bundle-coverage-policy coverage.policy.json \
  --json-report replay.json --junit-report replay.xml > replay.md
```

같은 디렉터리에서 `sparse.zip`의 제한을 `60s`로 바꾼 정책을 만들어 다시 비교하면 두 번들 모두 통과합니다.

```sh
sed 's/"45s"/"60s"/' coverage.policy.json > coverage-60s.policy.json
incident-to-promtool compare-bundle complete.zip sparse.zip \
  --after candidate.rules.yml --bundle-coverage-policy coverage-60s.policy.json \
  --json-report replay-60s.json --junit-report replay-60s.xml > replay-60s.md
```
