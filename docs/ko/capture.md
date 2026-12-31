# 내 Prometheus로 실행

- [긴 캡처 구간 나눠 조회하기](#긴-캡처-구간-나눠-조회하기)
- [Prometheus 인증](#prometheus-인증)
- [캡처할 시계열 계획](#캡처할-시계열-계획)
- [원본 시계열 스냅샷](#원본-시계열-스냅샷)
- [시계열 표본 간격 확인](#시계열-표본-간격-확인)
- [Alertmanager 웹훅으로 기대 동작 만들기](#alertmanager-웹훅으로-기대-동작-만들기)
- [캡처 요약 JSON](#캡처-요약-json)

`demo/demo.json`을 복사해 장애 시간과 메트릭, 룰 파일, 기대 동작을 바꿉니다. 기준 룰에서 기댓값을 가져오려면 [`record`를 사용하세요](record.md). 아래는 설정을 저장소 루트의 `incident.json`에 저장한 경우입니다.

```sh
python3 incident_to_promtool.py incident.json \
  --prometheus-url http://localhost:9090 --output incident.test.yml
promtool test rules incident.test.yml
```

저장된 API 응답이 있을 때는 `--matrix`로 로컬에서 변환할 수 있습니다. Prometheus의 `/api/v1/query`에 범위 선택자를 보냈을 때 반환되는 원본 `matrix` 응답을 사용합니다. 인증이 필요한 서버에 연결할 때는 토큰 파일이나 환경 변수를 지정할 수 있습니다. [Prometheus 인증](#prometheus-인증)

Prometheus의 요청당 조회 한도에 걸리는 긴 캡처는 여러 요청으로 나눌 수 있습니다. [긴 캡처 구간 나눠 조회하기](#긴-캡처-구간-나눠-조회하기)

- `start`와 `end`는 시간대가 포함된 캡처 구간입니다. `start`를 테스트의 시각 기준으로 고정합니다. `start`는 장애보다 앞에 두고, 룰의 `rate(...[5m])` 같은 조회 범위와 `for` 상태를 평가할 수 있게 충분한 사전 구간을 포함하세요.
- `selectors`에는 룰 평가에 필요한 원본 시계열 선택자를 넣습니다. `sample_interval`은 시계열 격자 간격, `evaluation_interval`은 테스트의 단일 평가 간격입니다. 발화 시점을 대조하려면 평가 간격을 운영과 맞추고 `start`도 운영 룰 그룹의 평가 시점에 맞추세요. 평가 시점이 다른 그룹은 테스트를 따로 생성하세요.
- `expectations[].at`는 `start`부터 센 시간이며 평가 간격에 맞춰야 합니다. `alerts: []`이면 해당 시점에 발화가 없어야 합니다. 발화를 기대할 때는 해당 알람의 모든 최종 라벨과 펼쳐진 주석을 지정합니다. `alertname`은 별도 필드에 둡니다.
- `rule_files`는 설정 파일이 있는 디렉터리를 기준으로 적습니다. `--rule-file`로 바꿀 때는 현재 작업 디렉터리가 기준입니다. 출력 파일에는 출력 디렉터리 기준 상대 경로가 기록됩니다.

`"sample_interval": "auto"`는 `evaluation_interval`과 캡처 구간에 있는 모든 표본의 `start` 기준 시간 차이를 나누어떨어지게 하는 가장 큰 간격을 밀리초 단위로 계산합니다. 빈 슬롯까지 펼쳐 모든 시계열의 합이 200만 칸 이내라면 이 간격을 사용해 표본 시각을 그대로 보존합니다. `--round-up`만 함께 지정해도 같은 방식으로 계산합니다.

`auto` 전용 옵션인 `--max-shift`에 양수를 지정하면, 정확한 간격으로 200만 칸을 넘길 때 아래 조건을 만족하는 더 큰 간격 중 가장 촘촘한 간격을 선택합니다.

- 평가 간격이 선택한 간격의 배수이며, 전체 슬롯은 200만 칸 이내입니다.
- 표본을 앞으로 미루는 시간은 허용치 이내입니다. 모든 표본은 캡처 구간 안에 남고 같은 시계열의 서로 다른 표본은 각기 다른 칸에 들어갑니다.

`incident.json`에서 `"sample_interval": "auto"`를 설정한 뒤 실행합니다.

```sh
python3 incident_to_promtool.py incident.json --prometheus-url http://localhost:9090 \
  --max-shift 2ms --output incident.auto.test.yml
```

선택한 간격과 실제 최대 이동 시간이 출력되며 간격은 테스트 파일에도 기록됩니다. 표본 이동은 알람 판정 시각에 영향을 줄 수 있습니다. 조건에 맞는 간격이 없으면 캡처 구간을 줄이거나 `selectors`를 좁히세요.

`"30s"`처럼 간격을 직접 지정하면 평가 간격은 그 배수여야 하며, 기본 변환은 표본 시각이 격자에 맞아야 합니다. 명시적으로 `--round-up`을 쓰면 표본을 다음 격자로 미루고 최대 이동 시간을 표시합니다. 이때 `end`도 격자에 맞춰야 하고, 같은 시계열의 두 타임스탬프가 한 칸에 들어가면 더 촘촘한 간격이 필요합니다.

기본 설정은 유한한 실수 표본만 허용합니다. 장애 JSON 최상위에 `"allow_nonfinite_samples": true`를 추가하면 Prometheus가 반환한 문자열 `"NaN"`, `"+Inf"`, `"-Inf"`도 테스트와 번들에 보존합니다. JSON의 `nonfinite_samples`에서 종류별 개수를 확인할 수 있습니다. 이 값들도 수집된 표본이므로 필수 메트릭과 표본 간격 검사에 포함됩니다. 누락된 표본은 빈 구간으로 남고, 원본 조회 API는 내부 stale 표식을 제외하므로 `absent()`처럼 해당 시각에 의존하는 룰은 이 방식으로 정확히 재현하기 어렵습니다. [비유한 표본 검사 예제](../alert-rules.md#replay-nan-and-infinite-samples)

## 긴 캡처 구간 나눠 조회하기

라이브 테스트 생성 명령과 `snapshot`, `inspect`, `bundle`은 기본적으로 선택자마다 전체 캡처 구간을 한 번에 조회합니다. `--chunk-window DURATION`을 지정하면 각 Prometheus 요청의 조회 범위가 지정한 길이 이내가 되도록 캡처를 나눕니다. 양수 기간과 `--prometheus-url`이 필요하며, 인증과 TLS 옵션도 함께 쓸 수 있습니다. [Prometheus 인증](#prometheus-인증)

같은 라이브 명령에 `--split-on-limit`을 지정하면 Prometheus 표본 수 한도 초과 오류(HTTP 422, `errorType: execution`)가 발생한 범위만 밀리초 단위로 이등분해 시간순으로 다시 조회합니다. `--chunk-window`를 함께 지정하면 처음부터 그 길이가 요청당 상한이며, `--split-on-limit`만 지정하면 전체 구간부터 요청합니다. 1ms 구간에서도 표본 수 한도를 넘거나 다른 HTTP 오류나 데이터 오류가 발생하면 캡처를 중단합니다.

```sh
python3 incident_to_promtool.py snapshot incident.json \
  --prometheus-url http://localhost:9090 --chunk-window 15m --split-on-limit \
  --output incident.matrix.json
```

첫 요청의 조회 범위는 `start`보다 1ms 앞에서 시작해 `start` 시각의 표본을 포함합니다. 이후 각 요청은 바로 이전 구간의 끝 다음부터 현재 구간의 끝까지 조회합니다. 모든 요청이 성공해야 결과를 만들며, 실패하면 출력 파일을 생성하지 않습니다. 합친 표본의 원본 시각은 스냅샷과 ZIP 안의 `matrix` 응답에 보존됩니다. 표준 형식으로 저장한 스냅샷, 테스트, 번들은 오프라인에서도 쓸 수 있습니다.

## Prometheus 인증

`--bearer-token-file PATH`는 Prometheus에 연결하는 테스트 생성 명령과 `record`, `bundle`, `snapshot`, `inspect`, `plan-capture`에서 사용할 수 있습니다. `--prometheus-url`을 함께 지정합니다. `--matrix`는 저장된 응답을 읽는 오프라인 모드라 인증 정보를 생략합니다.

파일에는 RFC 6750 형식의 Bearer 토큰 하나를 넣습니다. 끝에 줄바꿈(LF 또는 CRLF) 하나를 둘 수 있습니다. 명령 실행당 한 번 읽으며, 마운트된 Kubernetes Secret의 심볼릭 링크 경로도 사용할 수 있습니다. 파일 옵션을 지정하면 파일이 우선합니다. 파일 옵션을 생략하면 `PROMETHEUS_BEARER_TOKEN` 환경 변수의 토큰을 사용합니다.

사설 CA나 자체 서명 인증서를 쓰는 Prometheus에는 같은 명령에서 `--ca-file PATH`로 PEM CA 파일을 지정할 수 있습니다. `--prometheus-url`에는 HTTPS 주소를 쓰고, Bearer 인증이 필요하면 `--bearer-token-file`도 함께 지정합니다. 지정한 CA는 시스템 기본 신뢰 목록에 추가되고, 서버 이름과 인증서 유효 기간도 계속 검증합니다.

```sh
python3 incident_to_promtool.py snapshot incident.json \
  --prometheus-url https://prometheus.example.com \
  --ca-file /etc/prometheus/tls/ca.crt \
  --bearer-token-file /var/run/secrets/prometheus/token \
  --output incident.matrix.json
```

`--ca-file`을 쓰면 HTTPS 리디렉션 대상의 인증서도 검증하며, HTTP로 향하는 리디렉션은 오류로 처리합니다. `urllib`은 원래 요청에만 인증 헤더를 붙이므로 `--prometheus-url`에는 최종 Prometheus HTTPS 기본 URL을 지정하세요.

### 클라이언트 인증서로 연결 (mTLS)

클라이언트 인증을 요구하는 Prometheus에는 HTTPS `--prometheus-url`과 함께 `--client-cert-file PATH` 및 `--client-key-file PATH`를 지정합니다. 두 옵션은 함께 사용해야 합니다. 앞의 다섯 라이브 명령에서 지원하며, 파일에는 각각 PEM 인증서 체인과 암호화되지 않은 PEM 개인 키를 넣습니다. 서버 인증서와 호스트 이름도 검증합니다. 필요에 따라 `--ca-file`이나 `--bearer-token-file`을 추가할 수 있습니다.

아래는 클라이언트 인증서와 키를 읽기 전용 Kubernetes Secret으로 마운트한 예입니다.

```sh
python3 incident_to_promtool.py snapshot incident.json \
  --prometheus-url https://prometheus.example.com \
  --ca-file /etc/prometheus/tls/ca.crt \
  --client-cert-file /var/run/secrets/prometheus-client/tls.crt \
  --client-key-file /var/run/secrets/prometheus-client/tls.key \
  --output incident.matrix.json
```

mTLS를 쓰면 리디렉션은 원래 URL과 HTTPS 스킴, 호스트, 포트가 같을 때만 따릅니다. Bearer 토큰도 사용하는 경우 `--prometheus-url`에 최종 HTTPS 기본 URL을 지정하세요.

## 캡처할 시계열 계획

`plan-capture`는 알람 룰에 필요한 원본 시계열 선택자를 찾아줍니다. 저장소 루트의 Python 가상 환경에서 실행합니다.

```sh
python3 -m pip install '.[planner]'
python3 incident_to_promtool.py plan-capture demo/after.rules.yml \
  --alertname PaymentErrorsHigh --prometheus-url http://localhost:9090
```

Prometheus 룰 YAML은 위치 인자로 여러 개 지정할 수 있습니다. Prometheus와 같이 각 파일의 첫 문서를 읽습니다. 알람이 여러 개면 `--alertname`을 반복합니다. Kubernetes `PrometheusRule`은 [`export-rules`](kubernetes.md)로 변환한 YAML을 입력으로 사용합니다.

이 명령은 PromQL 식을 Prometheus 3.x의 실험적 `/api/v1/parse_query`에 보내 구문을 분석합니다. Prometheus 3.9와 3.11에서 확인했습니다. 시계열 표본 조회는 이후 캡처 단계에서 실행합니다. [Prometheus 구문 분석 API](https://prometheus.io/docs/prometheus/latest/querying/api/#parsing-a-promql-expressions-into-a-abstract-syntax-tree-ast) · [Prometheus 인증](#prometheus-인증)

출력은 `schema_version`이 `1`인 JSON으로, 요청한 `alertnames`, 따라간 `recording_rules`, 캡처할 `selectors`를 담습니다. `selectors` 배열을 장애 설정에 복사하거나 [설정 파일 없이 `record --auto-selectors`로 바로 기록하세요](record.md#prometheus에서-직접-기록하기). 상수식처럼 원본 시계열이 필요 없는 룰의 `selectors`는 빈 배열입니다. 룰 변경 전후에 참조하는 시계열이 달라지면 두 버전에서 얻은 선택자를 합쳐서 캡처하세요.

기록 룰을 참조하면 입력 파일에서 같은 이름의 메트릭을 생성하는 룰을 모두 따라갑니다. 예를 들어 `foo{service="pay"}`가 `bar{job="api"}`를 읽는 기록 룰 `foo`를 참조하면 `bar{job="api"}`를 제안합니다. 입력에서 빠진 기록 룰의 출력은 캡처 대상 메트릭으로 남습니다.

`--show-group-dependencies`를 추가하면 다른 그룹의 기록 룰을 참조하는 메트릭과 양쪽 그룹을 JSON의 `group_dependencies`에서 확인할 수 있습니다. 장애 JSON 최상위의 `"group_eval_order": ["paging", "recording"]`은 재생 시 두 그룹이 같은 시각에 평가되는 순서를 지정합니다. 실제 그룹 이름을 한 번씩 적으세요. 목록에 없는 그룹들의 순서는 정해지지 않고, 룰 파일에 없는 이름은 평가에 영향을 주지 않습니다. 운영 환경에서는 각 그룹이 별도로 평가됩니다. `demo --group-order` 예제에서는 기록 룰과 이를 읽는 경보를 한 그룹에 순서대로 배치해 최초 발화가 2분에서 1분으로 당겨집니다. [평가 순서 예제 실행](../alert-rules.md#replay-rule-group-order) · [실제 재생 결과](../../demo/group_order/review.md)

메트릭 이름이 없거나 하나로 확정되지 않는 선택자, `info()`, 순환 의존성, 내부 알람 상태 시계열은 오류로 처리합니다. 캡처의 `start`와 `end`는 범위 벡터와 하위 쿼리에 필요한 사전 구간, `offset`, `@`, 그룹의 `query_offset`, 알람의 `for`를 고려해 직접 정하세요.

## 원본 시계열 스냅샷

`snapshot`으로 장애 구간의 시계열을 저장해 두면, 이후 Prometheus 서버 연결 없이 테스트를 생성할 수 있습니다.

```sh
python3 incident_to_promtool.py snapshot incident.json \
  --prometheus-url http://localhost:9090 --output incident.matrix.json
python3 incident_to_promtool.py incident.json \
  --matrix incident.matrix.json --output incident.offline.test.yml
```

스냅샷 설정에는 시간대가 포함된 `start`와 `end`가 필요합니다. 서버에서 가져올 때는 `selectors`도 지정합니다. `sample_interval`, `evaluation_interval`, `rule_files`, `expectations`는 두 번째 명령에서 테스트를 생성할 때 채웁니다. 같은 구간을 재현할 수 있도록 `incident.json`도 스냅샷과 함께 보관합니다.

저장 파일은 Prometheus `matrix` 응답 형식이며, 지정 구간의 표본 시각을 밀리초 정밀도로 보존하고 라벨과 값을 그대로 담습니다. 저장된 응답을 합치려면 `snapshot`에 `--matrix part-a.matrix.json --matrix part-b.matrix.json`과 같이 입력을 반복 지정합니다. 같은 시계열에서 시각과 값이 일치하는 표본은 하나로 합칩니다. 구간 안에 표본이 없거나 같은 시각의 값이 충돌하거나, 응답에 경고 또는 네이티브 히스토그램이 있으면 오류로 처리합니다.

`--max-gap`을 지정하면 간격 검사를 통과한 캡처만 스냅샷으로 저장합니다. [파일 생성 전 표본 간격 검사](#파일-생성-전-표본-간격-검사)

## 시계열 표본 간격 확인

`inspect`는 캡처 구간에서 관측된 시계열별로 표본 수, 첫 표본과 마지막 표본의 UTC 시각, 구간 양끝의 공백, 연속된 두 표본 사이의 최장 간격을 보고합니다. 간격은 실제 표본 시각으로 계산합니다. 기본 출력은 Markdown이고, `--format json`은 간격의 시작과 끝도 기록합니다.

```sh
python3 incident_to_promtool.py inspect demo/demo.json \
  --matrix demo/incident.matrix.json --max-gap 30s
```

저장 응답은 `--matrix`를 반복해 지정할 수 있습니다. 서버에서 조회할 때는 시간대가 있는 `start`와 `end`, `selectors`를 설정하고 `--prometheus-url`을 사용합니다.

`--max-gap`에 양수 기간을 지정하면 첫 표본 전, 표본 사이, 마지막 표본 후의 공백 중 하나라도 제한을 초과할 때 실패합니다. 구간에 표본이 하나도 없을 때도 이 검사는 실패합니다. 검사 옵션을 모두 생략하면 빈 구간을 포함한 관측 결과를 그대로 보고합니다. 종료 코드는 검사 통과 또는 관측 결과만 보고할 때 `0`, 검사 실패 `1`, 잘못된 입력 `2`입니다.

### 파일 생성 전 표본 간격 검사

테스트 생성 명령과 `record`, `snapshot`, `bundle`도 `--max-gap`으로 같은 검사를 실행합니다. 라이브 조회와 저장된 `--matrix` 입력 모두에서 격자에 맞추기 전 관측된 시계열의 원본 시각으로 공백을 계산합니다. 공백이 제한과 같으면 통과합니다. 표본이 없거나 공백 하나라도 제한을 넘으면 출력 파일을 쓰기 전에 중단하고 종료 코드 `1`을 반환합니다. 시계열별로 어떤 공백이 검사에 걸렸는지 보려면 같은 입력으로 `inspect --max-gap`을 실행합니다.

```sh
mkdir -p demo/generated
python3 incident_to_promtool.py demo/demo.json \
  --matrix demo/incident.matrix.json --max-gap 30s \
  --summary-format json --output demo/generated/payment.covered.test.yml
```

검사를 통과하면 테스트 생성의 JSON 요약과 번들의 `capture.json`에 `coverage_gate`를 기록합니다. 여기에는 `max_gap_ms`와 `passed`가 들어갑니다. 번들의 `coverage.json`에는 검사 결과와 시계열별 간격을 담고, `capture.json`의 `generation_options`에 `--max-gap`을 기록해 재생성에도 적용합니다. 스냅샷은 Prometheus `matrix` 형식으로 저장합니다.

### 필수 메트릭 확인

`inspect`, 테스트 생성 명령, `record`, `snapshot`, `bundle`, `verify-bundle`에서 `--require-metric NAME`을 반복해 캡처에 필요한 메트릭을 지정합니다. 각 이름과 `__name__`이 정확히 일치하는 시계열 중 하나에서 캡처 구간 안의 원본 표본이 하나 이상 관측되면 통과합니다. `allow_nonfinite_samples`를 켜면 `NaN`이나 무한대인 표본도 포함합니다. 구간 안에서 관측이 이어졌는지는 `--max-gap`으로 확인합니다.

UTF-8 이름도 Prometheus에 저장된 값 그대로 검사합니다. 예를 들어 `plan-capture`가 계산한 선택자 `{__name__="system.cpu.utilization","cpu.mode"="user"}`에서 표본을 수집한 경우, 필수 메트릭은 `--require-metric system.cpu.utilization`으로 지정하세요. 공백이 있거나 숫자로 시작하는 이름은 셸에서 JSON 문자열을 한 인자로 전달합니다. 예를 들어 `--require-metric '"9 requests"'`는 이름이 정확히 `9 requests`인 메트릭을 검사합니다. [OpenTelemetry 캡처로 확인하기](../alert-rules.md#capture-a-metric-with-a-utf-8-name)

```sh
python3 incident_to_promtool.py inspect demo/demo.json \
  --matrix demo/incident.matrix.json --max-gap 30s \
  --require-metric payment_http_requests_total --require-metric up --format json
```

이 명령은 저장된 표본만 읽습니다. `30s` 간격 검사와 `payment_http_requests_total` 확인은 통과합니다. 필수 이름 `up`이 누락되어 종료 코드는 `1`입니다. JSON의 `required_metrics`에 확인한 이름 `names`, 누락한 이름 `missing`, 판정 `passed`가 표시됩니다. 테스트 생성, `record`, `snapshot`, `bundle`은 메트릭이 누락되면 파일을 쓰기 전에 중단하고 `1`로 종료합니다. 검사에 통과하면 테스트 생성 요약과 번들의 `capture.json`에 `required_metrics`를 기록합니다. 번들의 `generation_options`에도 필수 메트릭 옵션을 기록합니다. [번들 전체 검증](bundles.md#번들-전체-검증)

## Alertmanager 웹훅으로 기대 동작 만들기

저장해 둔 Alertmanager v4 일반 웹훅 JSON에서 발화 알람의 라벨과 주석을 읽어 기대 동작을 만들 수 있습니다. `expectations`의 해당 항목에 `alertmanager_webhook`을 지정합니다. 상대 경로는 설정 파일 기준입니다. 같은 설정을 로컬 `--matrix`와 `--prometheus-url` 캡처에 모두 사용할 수 있습니다. [Alertmanager 웹훅 문서](https://prometheus.io/docs/alerting/latest/configuration/#webhook_config)

```json
{
  "at": "7m",
  "alertname": "PaymentErrorsHigh",
  "alertmanager_webhook": "alertmanager.webhook.json",
  "drop_labels": ["cluster"]
}
```

- `at`는 `startsAt`, `endsAt`과 별도로 지정합니다. 캡처 시작부터의 시간이며 캡처 구간 안의 평가 시점이어야 합니다.
- 상태가 `firing`이고 `alertname`이 일치하는 항목의 라벨과 주석을 기대 동작에 사용합니다. `alertname` 라벨은 항상 제거합니다. `drop_labels`는 웹훅에서만 붙은 외부 라벨이나 라우팅용 라벨을 제외하는 선택 항목입니다.
- 라벨을 제외한 뒤 라벨과 주석이 같은 알람은 하나로 합칩니다. 라벨이 같고 주석이 다르면 오류로 처리합니다.
- `resolved` 항목은 건너뜁니다. 일치하는 발화 알람이 없거나 `truncatedAlerts`가 0보다 큰 웹훅은 오류로 처리합니다. 조용해야 하는 시점은 `alerts: []`로 지정하세요.

규칙 템플릿이 `$externalLabels`나 `$externalURL`을 읽으면 장애 JSON 최상위에 Prometheus의 `external_labels`와 `external_url`을 필요한 만큼 지정하세요. `external_url`에는 규칙을 평가한 Prometheus의 공개 주소를 사용합니다. 웹훅의 `externalURL`은 Alertmanager 주소입니다. `promtool`은 이 값을 템플릿에 전달합니다. 예를 들어 규칙이 외부 `cluster` 값으로 `source_cluster`를 만들면 기대 라벨에 `source_cluster`를 넣고, 전달 시에만 붙은 `cluster`는 위 예제처럼 `drop_labels`로 제외하세요. [결제 경보 템플릿과 기대값](../alert-rules.md#replay-a-rule-that-uses-prometheus-external-labels-or-url)

라우팅, 사일런스, 억제 설정은 웹훅에 포함된 알람 집합에 영향을 줍니다. 선택한 평가 시점에 해당 알람에서 기대하는 발화 인스턴스 전체를 담은 웹훅을 사용하세요.

웹훅의 각 경보가 새 Alertmanager 설정에서 어느 수신자로 연결되는지는 `check-routing`으로 검사합니다. 예를 들어 결제 경보의 `severity`를 `page`에서 `warning`으로 바꾸면 최초 발화는 여전히 5분 30초지만, 예제 설정에서 수신자는 `payments-oncall`에서 `payments-triage`로 바뀝니다. [로컬에서 수신자 검사 실행](../routing.md#check-which-alertmanager-receiver-matches)

설치한 CLI에서 `incident-to-promtool demo --routing`을 실행하면 결제 호출과 경고가 어느 수신자로 가는지 확인할 수 있습니다. `--output-dir routing-replay`를 더하면 웹훅과 설정, 변경별 JSON·JUnit 보고서, Alertmanager API 응답 예제와 라벨만 남긴 재생용 파일을 함께 저장합니다. [라우팅 데모 설치와 실행](../routing.md#try-the-alertmanager-routing-demo)

저장한 웹훅이 없어도 `amtool alert query -o json`으로 현재 경보를 가져와 재생할 수 있습니다. `--verify-api-receivers`를 지정하면 현재 설정이 고른 수신자와 API가 경보별로 기록한 수신자가 일치하는지도 확인합니다. [운영 경보를 PR 검사에 연결하기](../routing.md#capture-alerts-from-a-running-alertmanager)

운영 웹훅을 저장소에 추가할 때는 `prepare-routing-capture`로 경보별 라벨만 담은 JSON을 만들 수 있습니다. 기본값은 모든 라벨 값을 그대로 보존하므로 커밋할 값을 먼저 확인하세요. 결제 예제는 `--keep-label`로 `alertname`과 `severity`만 남기고, `--verify-config`로 지정한 두 설정에서 각 경보가 원본과 같은 수신자에게 연결되는지 검사합니다. [운영 웹훅을 라우팅 테스트로 만드는 예제](../routing.md#prepare-a-webhook-for-routing-tests)

Alertmanager v4 웹훅의 `receiver`는 해당 알림을 받은 수신자 한 곳을 기록합니다. `--verify-webhook-receiver baseline.yml`로 장애 당시 설정을 지정하면, 웹훅에 포함된 모든 경보가 그 수신자를 선택하는지 확인합니다. `continue: true`로 감사용 수신자도 함께 선택하면 검사를 통과합니다. 배포한 설정이 Git에 있으면 `--verify-webhook-receiver-at "$DEPLOYED_SHA" alertmanager.yml`로 읽고, `--verify-config alertmanager.yml`로 작업 중인 파일에서도 라벨을 줄인 뒤 같은 결과가 나오는지 확인하세요. 기록과 불일치하면 종료 코드 `1`, 입력이 잘못되면 `2`이며 새 픽스처를 쓰기 전에 중단합니다. [결제 온콜 웹훅으로 재현하기](../routing.md#verify-the-receiver-on-a-saved-webhook)

Grafana Alerting의 기본 웹훅은 `--input-format grafana-webhook`으로 읽습니다. `version`이 문자열 `"1"`이고 `truncatedAlerts`가 정수 `0`인 전체 알림을 사용하세요. `--minimize-labels`와 함께 기준·후보 설정을 각각 `--verify-config`로 지정하면 모든 경보의 수신자별 경로 매칭 횟수를 보존합니다. 결제 예제는 `pod`와 `tenant`를 제거하고, 온콜 경로가 한 번에서 두 번으로 늘어나는 현상을 재현하는 데 필요한 `cluster`를 남깁니다. `alertname`은 원본에 있으면 보존하며, 나중에도 필요한 라벨은 `--keep-label`로 지정할 수 있습니다. 커밋 전에는 남은 라벨 값도 확인하세요. [Grafana 웹훅으로 라우팅 변경 검사하기](../routing.md#replay-a-grafana-webhook)

라우팅 설정을 바꾸는 PR에서는 `compare-routing` Action의 `webhook-dir`에 장애 웹훅을 모아 둔 폴더를 지정하세요. `webhook-ref`를 PR의 기준 커밋으로 고정하면 PR에서 삭제하거나 수정한 웹훅도 원래 내용으로 재생합니다. `include-webhook-ref`에 PR의 최신 커밋을 추가하면 이번에 새로 넣거나 고친 캡처까지 두 라우팅 설정으로 검사합니다. `fail-on: protected-removal`과 `protect-receivers`로 결제 당직 수신자를 지정하면 감사용 수신자를 정리하는 변경은 통과하고, 기존 결제 호출에서 당직 수신자가 빠지면 실패합니다. 기준 캡처에서 당직 수신자를 한 번도 거치지 않았다면 도구가 해당 이름을 알려줍니다. GitLab이나 Jenkins에서는 `--junit-report`로 각 경보를 테스트 케이스로 확인할 수 있습니다. [JUnit 적용 예제](../routing.md#publish-routing-results-as-junit) · [결제 예제](../routing.md#protect-an-on-call-receiver) · [PR에 적용할 워크플로](../routing.md#run-the-receiver-check-on-pull-requests)

라우팅 검사가 실패하면 GitHub Checks에서 최대 10개 경보의 캡처 경로, 경보 번호, 실패한 검사 이름을 볼 수 있습니다. 전체 경보는 JSON 보고서에 남습니다. 로컬에서 같은 실패를 재현할 때는 보고서의 `before.commit`과 `after.commit`을 사용하세요. [같은 커밋으로 재현하기](../routing.md#run-the-receiver-check-on-pull-requests)

수신자 이름이 그대로여도 결제 당직용 웹훅이 설정에서 빠질 수 있습니다. `--fail-on integration-removal`은 캡처한 경보가 기존 수신자를 잃거나, 계속 매칭되는 수신자에서 같은 종류의 알림 연동 수가 줄면 실패합니다. 결제 예제에서는 당직 수신자의 `webhook_configs`가 1개에서 0개로 줄어 호출만 실패하고 일반 경고는 통과합니다. [결제 웹훅 삭제 재현](../routing.md#catch-a-removed-notification-integration)

온콜 웹훅 하나의 주소만 스테이징 주소로 바꾸면 수신자 이름과 웹훅 개수는 그대로입니다. `--fail-on webhook-target-removal`은 결제 호출이 기존 목적지를 잃었다고 표시합니다. 보고서에는 해당 수신자와 개수만 기록합니다. [웹훅 목적지 변경 재현](../routing.md#catch-a-webhook-redirected-to-a-different-destination)

웹훅 주소를 유지하고 `send_resolved: false`로 바꾸면 장애 발생 알림은 계속 가지만 복구 알림이 끊깁니다. `--fail-on resolved-webhook-loss`는 기존 목적지에서 복구 알림을 잃는 경보를 PR에 표시합니다. [복구 알림 중단 재현](../routing.md#catch-a-webhook-that-stops-sending-recovery-notifications)

결제 호출 하나가 같은 당직 수신자의 두 경로에 걸리면 `--fail-on duplicate-match-increase`가 매칭 수 증가를 찾아냅니다. 이 사례를 재현하는 캡처를 만들 때 `--verify-config overlap.yml --verify-match-counts`를 지정하면, `cluster` 라벨을 빼서 매칭 수가 두 번에서 한 번으로 줄어드는 것도 확인할 수 있습니다. [겹치는 라우팅 규칙 재현](../routing.md#catch-overlapping-routes-to-the-same-receiver)

한 PR에서 웹훅 삭제와 중복 매칭을 함께 검사하려면 CLI에서 `--fail-on`을 두 번 지정하거나 Action의 `fail-on`에 검사 이름을 한 줄씩 적으세요. 결제 예제의 `combined.json`에는 호출 한 건에 실패 원인 두 가지가 기록되고 일반 경고는 통과합니다. `combined.junit.xml`에서도 두 경보 중 한 건만 실패합니다. [여러 검사를 함께 실행하는 예제](../routing.md#check-several-routing-conditions-in-one-replay)

결제 예제는 조용한 시점을 수동으로 지정하고, 장애 시작 5분 시점의 발화 기대값은 합성 웹훅에서 읽습니다.

```sh
mkdir -p demo/generated
python3 incident_to_promtool.py demo/alertmanager.incident.json \
  --matrix demo/incident.matrix.json --output demo/generated/alertmanager.test.yml \
  --summary-format json > demo/generated/alertmanager.capture.json
python3 incident_to_promtool.py compare demo/generated/alertmanager.test.yml \
  --before demo/before.rules.yml --after demo/after.rules.yml \
  --capture-summary demo/generated/alertmanager.capture.json
```

## 캡처 요약 JSON

`--summary-format json`을 지정하면 기본 텍스트 요약 대신 JSON을 표준 출력으로 보냅니다. `--output`은 생성할 테스트 파일 경로입니다.

```sh
python3 incident_to_promtool.py incident.json --prometheus-url http://localhost:9090 \
  --output incident.capture.test.yml --summary-format json > capture.json
```

- `schema_version`은 `1`입니다. `fixture_path`와 `fixture_sha256`은 출력 파일의 경로와 SHA-256 해시입니다. `start`와 `end`는 UTC입니다.
- `evaluation_interval_ms`, `sample_interval_ms`, `max_shift_ms`, `max_shift_limit_ms`는 평가 간격, 선택한 표본 간격, 실제 최대 이동, 이동 허용치를 밀리초로 기록합니다. 허용치는 `--max-shift`에 지정한 값, 수치 간격에 `--round-up`을 쓴 경우에는 간격에서 1ms를 뺀 값, 그 외에는 `null`입니다. `sampling_mode`는 `fixed_exact`, `fixed_round_up`, `auto_exact`, `auto_bounded` 중 하나입니다.
- `series_count`, `sample_count`, `shifted_sample_count`, `checkpoint_count`, `expanded_slots`는 시계열, 표본, 이동한 표본, 기대 동작 검사, 빈 칸을 펼친 전체 슬롯 수입니다. 선택자가 겹쳐 같은 표본을 여러 번 받아도 `sample_count`에는 한 번만 셉니다.
- 설정 파일 없이 `record`를 실행하면 `recording.source`에 입력 종류(`kind`)와 캡처 구간 선택 방식(`window`)이 기록됩니다. 저장한 응답은 입력 수(`matrix_count`), 서버 조회는 선택자 지정 방식(`selector_mode`)과 개수(`selector_count`)를 남깁니다.
- `record`의 `recording.alerts`에는 경보 이름과 발화 상태였던 평가 시점 수(`firing_checkpoints`)가 담깁니다. `first_firing_offset_ms`와 `last_firing_offset_ms`는 처음과 마지막으로 발화 상태였던 시각을 캡처 시작부터 밀리초로 표시합니다. 한 번도 발화하지 않은 경보는 두 값이 모두 `null`입니다.
