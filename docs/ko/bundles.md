# 장애 재현 번들

- [번들 전체 검증](#번들-전체-검증)
  - [여러 번들 검증](#여러-번들-검증)
  - [Git 디렉터리에서 번들 찾기](#git-디렉터리에서-번들-찾기)
- [번들에서 룰 변경 비교](#번들에서-룰-변경-비교)
  - [현재 기준 룰로 비교](#현재-기준-룰로-비교)
  - [번들의 최초 발화 지연 검사](#번들의-최초-발화-지연-검사)
  - [번들의 표본 간격 검사](#번들의-표본-간격-검사)
  - [번들별 표본 검사 정책](#번들별-표본-검사-정책)

`record --bundle`은 한 번 캡처한 시계열로 [기준 룰의 기대 동작을 자동으로 기록](record.md#zip-하나로-장애-재현하기)하고 검증한 뒤 아래와 같은 형식의 ZIP을 만듭니다. `--summary-format json`을 추가하면 번들의 `capture.json`과 같은 요약을 출력합니다.

`bundle`은 한 번 캡처한 시계열로 스냅샷과 테스트를 만들고, 오프라인에서 다시 실행할 파일을 ZIP 하나에 담습니다. `--output`에는 새 ZIP 경로를 지정합니다.

```sh
mkdir -p demo/generated
python3 incident_to_promtool.py bundle demo/alertmanager.incident.json \
  --matrix demo/incident.matrix.json --output demo/generated/payment.zip
unzip -q demo/generated/payment.zip -d demo/generated/payment
(cd demo/generated/payment && promtool test rules incident.test.yml)
```

시계열은 `--matrix`를 반복해 지정하거나 `--prometheus-url`로 가져옵니다. `--rule-file`을 반복해 설정의 룰 파일을 바꿀 수 있습니다. `--round-up`과 `--max-shift`는 테스트를 생성할 때와 같은 의미입니다.

`--max-gap`을 지정하면 간격 검사를 통과한 캡처만 번들로 저장합니다. [파일 생성 전 표본 간격 검사](capture.md#파일-생성-전-표본-간격-검사)

| 파일 | 내용 |
| --- | --- |
| `incident.json` | 룰을 번들 내부의 상대 경로로 지정하고 기대 동작을 `alerts`에 담은 오프라인 설정 |
| `incident.matrix.json` | 시각을 그대로 보존한 원본 시계열 스냅샷 |
| `incident.test.yml` | `promtool`에서 바로 실행할 테스트 |
| `capture.json` | 상대 테스트 경로, SHA-256, `generation_options` 배열을 담은 캡처 요약 |
| `coverage.json` | 캡처 구간의 표본과 간격에 대한 관측 결과 |
| `rules/rules-N.yml` | 사용한 룰 파일의 원본 바이트 |
| `manifest.json` | 번들 데이터 파일 전체의 SHA-256을 기록한 버전 1 매니페스트 |

Alertmanager 웹훅을 사용했다면 기대 동작에 쓰는 라벨과 주석만 오프라인 설정에 남습니다. Prometheus 조회 주소, 인증 토큰, 실시간 조회 선택자는 캡처 단계에서만 사용합니다.

압축을 푼 디렉터리에서 같은 버전의 CLI로 `incident.json`과 `incident.matrix.json`을 읽으면 테스트를 바이트 단위로 다시 생성할 수 있습니다. 출력은 같은 디렉터리 안에 새 파일로 지정하고, 생성에 사용한 옵션은 `capture.json`의 `generation_options`에 기록된 그대로 전달합니다.

공유 전에는 라벨 이름과 개수를 확인한 뒤 [필요한 값만 가린 새 ZIP](record.md#공유-전-라벨-값-가리기)을 만들 수 있습니다.

## 번들 전체 검증

새 번들의 `manifest.json`은 `schema_version`이 `1`이며, `files`는 번들 데이터 파일 경로를 각각의 SHA-256에 대응시킵니다. `capture.json`의 `bundle_manifest_version`은 해당 ZIP에 `manifest.json`이 필요하다는 표시입니다.

위 예제로 만든 ZIP을 Python CLI만으로 바로 검사할 수 있습니다. 기본 출력은 Markdown입니다. `--format json`의 `schema_version`은 `1`이며, `bundle_path`와 `verified_files`에 ZIP 경로와 검증한 파일 목록을 기록합니다.

```sh
python3 incident_to_promtool.py verify-bundle demo/generated/payment.zip --format json
```

전체 검증에는 `manifest.json`이 필요합니다. 종료 코드는 검증을 통과하면 `0`, 형식이 잘못됐거나 파일과 해시가 일치하지 않으면 `2`입니다. 이 검사는 ZIP 내부 파일과 동봉된 해시의 일치 여부를 확인합니다. 작성자와 배포 출처를 확인하려면 신뢰할 수 있는 서명이나 별도의 출처 기록이 필요합니다.

해시가 일치해도 룰이 기대한 대로 발화하는지는 별도로 검사해야 합니다. `--replay`를 추가하면 각 번들의 해시를 먼저 검증하고, 저장된 룰과 테스트를 임시 디렉터리에서 `promtool`로 재생합니다. 재생 결과가 기대와 다르면 `1`, 실행 오류가 나면 `2`로 종료합니다. 실행 파일은 `PATH`에서 찾으며 `--promtool /path/to/promtool`로 직접 지정할 수 있습니다.

```sh
python3 incident_to_promtool.py verify-bundle demo/generated/payment.zip --replay --format json
```

JSON의 `replay`에는 통과 여부(`passed`), 일치한 검사 수(`matched`), 전체 검사 수(`total`)가 들어갑니다. `mismatches`는 불일치한 검사마다 테스트 그룹 번호(`group`), 경보 이름(`alertname`), 시작부터 경과한 밀리초(`offset_ms`)를 표시합니다. 재생은 표본 검사, 여러 ZIP, Git 커밋 및 디렉터리 검사와 함께 쓸 수 있습니다.

`--max-gap` 또는 `--require-metric`을 지정하면 전체 파일의 SHA-256을 확인한 뒤 원본 표본에 해당 검사를 적용합니다. 이름을 여러 개 확인하려면 `--require-metric`을 반복합니다. `--format json`에는 [`inspect`와 같은 구조](capture.md#시계열-표본-간격-확인)의 `coverage`가 추가됩니다.

```sh
python3 incident_to_promtool.py verify-bundle demo/generated/payment.zip \
  --max-gap 30s --require-metric payment_http_requests_total --format json
```

결제 번들은 두 검사를 통과합니다. 제한을 `29s`로 바꾸면 간격 초과를, `--require-metric up`을 추가하면 메트릭 누락을 보고하고 `1`로 종료합니다. 원본 구간이 비어도 판정을 보고하고 `1`로 종료합니다. 매니페스트 누락, 해시 불일치, 잘못된 원본 설정이나 표본은 입력 오류 `2`로 처리합니다.

### 여러 번들 검증

`verify-bundle`에 ZIP 경로를 여러 개 지정하면 입력 순서대로 각 ZIP의 매니페스트에 기록된 모든 파일의 SHA-256을 검증합니다. 아래 명령은 예제에서 내보낸 두 ZIP을 설치한 Python CLI로 검사합니다. [예제 ZIP 만들기](payment-demo.md#번들-표본-검사-예제)

```sh
cd coverage-example
incident-to-promtool verify-bundle complete.zip sparse.zip \
  --bundle-coverage-policy coverage.policy.json \
  --json-report verification.json --junit-report verification.xml
```

`compare-bundle`과 같은 정책을 사용하며 `source`는 명령에 적은 ZIP 경로와 정확히 맞춥니다. 두 ZIP 모두 해시 검증을 통과합니다. `sparse.zip`의 표본 공백은 `60s`로 `45s` 제한을 넘어 명령은 `1`로 종료합니다. 모든 ZIP에 같은 기준을 적용하려면 `--max-gap`이나 반복 가능한 `--require-metric`을 지정합니다. 두 옵션은 함께 쓸 수 있습니다.

Git에 보관한 ZIP은 `--bundle-ref 'HEAD^1'`과 같이 커밋을 지정해 검증합니다. ZIP과 정책을 같은 확정 커밋에서 읽으며 경로는 저장소 루트 기준입니다. 다른 Git 저장소를 사용하려면 `--repo DIR`을 함께 지정합니다.

ZIP 하나는 기본적으로 단일 번들 형식으로 출력합니다. `--batch`를 지정하면 ZIP이 하나여도 일괄 형식을 사용하며 해당 ZIP의 누락이나 손상도 결과에 포함합니다. 일괄 JSON의 최상위 `passed`는 전체 통과 여부입니다. `summary`에는 전체 `total`, 통과 `passed`, 표본 검사 실패 `coverage_failed`, 오류 `errors` 건수가 들어갑니다. 입력 순서대로 나열한 `bundles`의 각 항목에는 `bundle_path`와 `status`가 있습니다. 기본 `status`는 `passed`, `coverage_failed`, `error` 중 하나입니다.

`--replay`를 쓰면 재생한 각 항목에 `replay`가 추가됩니다. 재생만 실패한 ZIP은 `replay_failed`, 표본 검사와 재생이 모두 실패한 ZIP은 `coverage_and_replay_failed`로 표시하고 `summary`에도 같은 이름으로 집계합니다. 각 ZIP은 한 번만 셉니다.

정책을 사용하면 JSON의 `policy`에 경로 `path`, 파일 바이트의 `sha256`, Git에서 읽었을 때의 `commit`을 담습니다. Git 검증에는 ZIP을 읽은 `bundle_commit`도 포함됩니다.

위 명령은 Markdown을 표준 출력에 표시하고, 같은 검사 결과를 JSON과 JUnit XML로 저장합니다. `--json-report`와 `--junit-report`는 각각 또는 함께 쓸 수 있으며 서로 다른 새 파일 경로를 지정합니다. JUnit에는 ZIP마다 무결성 테스트 케이스가 하나 있습니다. 무결성을 확인한 ZIP은 요청한 표본 간격과 필수 메트릭 검사마다 테스트 케이스가 추가됩니다. `--replay`를 쓰면 `Bundle replay`에 재생한 ZIP당 테스트 케이스가 하나씩 추가됩니다. ZIP 오류는 `<error>`, 표본 기준 실패와 재생 불일치는 `<failure>`로 기록됩니다.

최대 간격이 한도를 넘으면 실패 메시지에 해당 시계열과 가장 긴 공백의 시작·종료 시각(UTC)이 나옵니다. 공백은 캡처 시작부터 첫 표본까지(`leading gap`), 두 표본 사이(`inter-sample gap`), 마지막 표본부터 캡처 종료까지(`trailing gap`) 중 하나입니다. 표본이 하나도 없으면 확인한 캡처 구간을 표시합니다.

일괄 검증은 ZIP 하나에 오류가 있어도 나머지를 끝까지 검사하고 요청한 리포트를 저장합니다. 종료 코드는 ZIP이나 실행 오류가 하나라도 있으면 `2`, 오류 없이 표본 검사나 재생에서 실패하면 `1`, 모두 통과하면 `0`입니다. 공통 옵션이나 정책이 잘못됐거나 출력 파일을 만들 수 없으면 표준 오류에 원인을 표시하고 `2`로 종료하며 새 리포트는 생성하지 않습니다.

### Git 디렉터리에서 번들 찾기

```sh
incident-to-promtool verify-bundle --bundle-dir incidents --max-gap 45s
incident-to-promtool verify-bundle --bundle-dir incidents --changed-since 'HEAD^1' \
  --bundle-coverage-policy policies/incidents.json --format json
```

`--bundle-dir`는 저장소 루트 기준의 디렉터리 이름이며 `.`은 저장소 전체를 가리킵니다. 기본 후보 커밋은 `HEAD`입니다. 다른 커밋은 `--bundle-ref`, 다른 저장소는 `--repo`로 지정합니다. 하위 디렉터리까지 탐색해 확장자가 `.zip`인 파일을 대소문자 구분 없이 찾아 Git 경로순으로 검사합니다. 디렉터리 검증에 쓰는 ZIP 경로는 UTF-8이어야 합니다. ZIP 경로가 심볼릭 링크면 해당 항목에 오류를 기록합니다.

전체 디렉터리를 검사할 때는 커밋의 파일 목록을 한 번 조회하고 ZIP을 하나씩 읽습니다. Linux에서 서로 다른 작은 결제 장애 ZIP 384개(합계 약 1 MiB)에 `--max-gap 30s`와 필수 메트릭 검사를 적용했습니다. 같은 저장소에서 이전 버전(`214f2cd`)과 교대로 5회 측정한 실행 시간 중앙값은 1.56초에서 0.34초로 줄었고, 검증 중 Git 프로세스 실행 횟수는 770회에서 3회로 줄었습니다.

`--changed-since BASE`는 지정한 두 커밋의 트리를 직접 비교합니다. 후보에 추가된 경로와 내용·파일 모드가 바뀐 ZIP을 선택하며 이름을 바꾼 ZIP은 새 경로로 검사합니다. 삭제한 경로는 후보 목록에서 빠집니다. 후보 디렉터리에 ZIP이 하나도 없으면 오류 `2`입니다. ZIP이 있지만 변경된 대상이 없으면 검사 건수가 0인 리포트를 출력하고 `0`으로 종료합니다.

`--bundle-coverage-policy`는 후보 디렉터리의 모든 ZIP과 대조합니다. 정책 파일이 새로 추가되거나 바뀌면 모든 ZIP을 다시 검사합니다. 공통 옵션 `--max-gap`이나 `--require-metric`을 바꿔 기존 ZIP에도 적용할 때는 디렉터리 전체 검사를 실행합니다. JSON의 `selection.directory`와 `selection.available`은 탐색 경로와 발견한 ZIP 수이고, `summary.total`은 이번 검사 건수입니다. `--changed-since`를 쓰면 `selection.base_commit`에 기준 커밋을, 파일 정책도 함께 쓰면 `selection.policy_changed`에 정책 변경 여부를 기록합니다.

## 번들에서 룰 변경 비교

`compare-bundle`은 ZIP에서 테스트를 바로 읽습니다. 기본 비교에는 ZIP에 담긴 기준 Prometheus 룰을 사용합니다. 번들 내부 `capture.json`에 기록된 테스트의 SHA-256을 확인하고, 같은 테스트로 기준 룰과 수정 룰을 비교합니다. 매니페스트가 있는 번들에서는 `incident.test.yml`과 `capture.json`을 매니페스트와 대조합니다. ZIP에 담긴 기준 룰을 사용하면 해당 룰도 대조합니다. 기존 ZIP도 `capture.json`의 테스트 해시로 검증해 비교할 수 있습니다. [번들 전체 검증](#번들-전체-검증)

```sh
mkdir -p demo/generated
python3 incident_to_promtool.py bundle demo/alertmanager.incident.json \
  --matrix demo/incident.matrix.json --rule-file demo/before.rules.yml \
  --output demo/generated/payment-baseline.zip
python3 incident_to_promtool.py compare-bundle demo/generated/payment-baseline.zip \
  --after demo/after.rules.yml --json-report demo/generated/payment-comparison.json
```

결제 예제에서 기준 룰은 검사 2개 중 1개를 충족하고, 수정 룰은 2개 모두 충족합니다. 수정 룰 파일이 여러 개면 `--after`를 반복합니다. 수정 룰이 Kubernetes `PrometheusRule`이면 `--rule-format kubernetes`를 추가합니다. ZIP의 기준 룰은 Prometheus 룰 형식으로 읽습니다.

파일 비교와 Git 비교 모두 ZIP 경로를 위치 인자로 여러 개 지정할 수 있습니다. 각 ZIP의 테스트를 입력 순서대로 실행합니다. 기본 비교에서는 ZIP마다 자기 기준 룰을 사용하고, 모든 ZIP에 동일한 수정 룰을 적용합니다. 같은 ZIP 경로를 반복하거나 배치에 잘못된 입력이 있으면 종료 코드 `2`로 처리합니다. 리포트는 비교를 완료한 배치에 대해 생성됩니다.

전체 집계와 번들별 결과를 Markdown으로 표준 출력에 보냅니다. JSON은 `--json-report`, JUnit XML은 `--junit-report`로 저장합니다. 게이트는 `compare`와 같은 `strict`와 `regressions`를 지원합니다. 종료 코드는 게이트 통과 `0`, 게이트 실패 `1`, 입력 또는 실행 오류 `2`입니다. [룰 변경 전후 비교](compare.md) · [JUnit XML 리포트](compare.md#junit-xml-리포트)

JSON에는 ZIP 하나를 비교할 때 기존 `bundle` 객체를, 여러 개면 `bundles` 배열을 기록합니다. `bundles`와 `fixtures`는 입력 순서대로 대응합니다. 각 번들 항목에는 ZIP 경로 `path`와 ZIP 내부의 기준 룰 경로 목록 `rule_files`가 있습니다. `fixtures` 항목의 `path`와 `capture_summary`는 각각 `ZIP!incident.test.yml`, `ZIP!capture.json` 형식입니다.

ZIP에 담긴 기준 룰로 Git 비교를 하려면 `--bundle-ref`, `--after-ref`, `--rule-file`을 함께 지정합니다. ZIP과 룰 경로는 저장소 루트 기준입니다. 수정 룰이 여러 개면 `--rule-file`을 반복하고, 다른 저장소에서 읽으려면 `--repo DIR`을 지정합니다.

```sh
python3 incident_to_promtool.py compare-bundle \
  tests/fixtures/payment-baseline.zip tests/fixtures/checkout-baseline.zip \
  --bundle-ref 'HEAD^1' --after-ref HEAD \
  --rule-file prometheus/payment.rules.yml --rule-file prometheus/checkout.rules.yml \
  --json-report review.json
```

여러 ZIP을 지정하면 Git 프로세스 하나가 `--bundle-ref`의 ZIP 내용을 입력 순서대로 읽습니다. JSON의 `commits.before`는 ZIP을 읽은 커밋, `commits.after`는 수정 룰을 읽은 커밋입니다.

### 현재 기준 룰로 비교

번들을 만들 때 실패했던 검사를 이후 수정했고, 새 변경이 그 문제를 재현한다고 가정합니다. 캡처 당시 룰을 기준으로 삼으면 `regressions` 게이트는 이를 기존 실패로 집계합니다. 현재 PR의 기준 룰을 적용하면 새로 실패한 검사로 잡을 수 있습니다.

로컬 파일로 비교할 때는 `--before`와 `--after`에 각 룰을 지정합니다. 둘 다 반복할 수 있습니다. 결제 예제에서 문제를 고친 룰을 현재 기준으로 사용하면, 예전 룰을 다시 적용하는 변경이 회귀로 판정됩니다.

```sh
python3 incident_to_promtool.py compare-bundle demo/generated/payment-baseline.zip \
  --before demo/after.rules.yml --after demo/before.rules.yml --gate regressions
```

Git 비교에서는 `--bundle-ref`와 `--after-ref`를 지정하고, `--before-rule-file`과 `--after-rule-file`로 양쪽 룰 경로를 제공합니다. 두 룰 옵션은 반복할 수 있습니다. ZIP과 기준 룰은 `--bundle-ref`에서 읽고, 수정 룰은 `--after-ref`에서 읽습니다. 각 경로는 저장소 루트 기준입니다. 양쪽 경로를 제공하는 방식과 ZIP에 담긴 기준 룰을 쓰는 `--rule-file` 방식 중 하나를 선택합니다.

```sh
python3 incident_to_promtool.py compare-bundle tests/fixtures/payment-baseline.zip \
  --bundle-ref 'HEAD^1' --after-ref HEAD \
  --before-rule-file prometheus/payment.rules.yml \
  --after-rule-file prometheus/payment/alerts.yml \
  --after-rule-file prometheus/payment/recording.yml --gate regressions
```

외부 룰 목록은 모든 ZIP에 공통으로 적용합니다. `--rule-format kubernetes`는 외부 기준 룰과 수정 룰 모두에 적용합니다. JSON 최상위 `rule_files.before`와 `rule_files.after`에는 실제 비교에 사용한 외부 룰 경로가 기록됩니다. `bundle.rule_files`와 `bundles`의 각 `rule_files`는 ZIP에 담긴 룰 멤버 경로입니다.

### 번들의 최초 발화 지연 검사

`compare-bundle`에서 `--timeline-alertname`, `--timeline-end`와 함께 `--timeline-max-delay`, `--timeline-quiet-through`, `--timeline-fire-by`, `--timeline-resolve-by`, `--timeline-max-refires`, `--timeline-max-firing-instances`, `--timeline-max-distinct-instances` 중 하나 이상을 지정하면 체크포인트 검사에서 검증한 테스트와 룰로 지정한 타임라인 조건을 검사합니다. ZIP에 보관한 기준 룰과 외부 기준 룰 모두 사용할 수 있습니다.

```sh
python3 incident_to_promtool.py compare-bundle demo/generated/payment-baseline.zip \
  --after demo/after.rules.yml --timeline-alertname PaymentErrorsHigh \
  --timeline-end 10m --timeline-max-delay 0s --timeline-fire-by 7m \
  --json-report demo/generated/payment-timing.json
```

여러 ZIP을 비교할 때는 `--timeline-bundle`에 입력 목록의 ZIP 경로 하나를 그대로 적습니다. ZIP 하나를 비교할 때는 그 파일을 기본으로 선택합니다.

JSON의 `timeline`에는 선택한 `bundle`, 기준 룰의 출처 `baseline_source`(`bundle` 또는 `rules`), 실제 비교한 `rule_files.before`와 `rule_files.after`를 기록합니다. ZIP의 기준 룰을 사용하면 `before` 목록은 번들 내부의 룰 멤버 경로입니다. Git 비교에서는 `timeline.fixture_commit`에 ZIP에서 테스트를 읽은 커밋을 기록합니다. [PR에서 최초 발화 지연 검사](ci.md#pr에서-최초-발화-지연-검사)

### 번들의 표본 간격 검사

`compare-bundle --bundle-max-gap`은 각 ZIP에 담긴 원본 표본에 양수 간격 제한을 적용합니다. `--bundle-require-metric NAME`을 반복하면 각 ZIP에서 지정한 메트릭을 모두 확인합니다. 두 옵션은 각각 또는 함께 사용할 수 있습니다. 매니페스트와 대조한 `incident.json`에서 캡처 구간을 읽고, `incident.matrix.json`에서 격자 이동 전 표본을 읽습니다. Git 비교에서는 `--bundle-ref`의 ZIP에서 읽습니다. 매니페스트가 있는 기존 ZIP에 적용할 수 있으며, `coverage.json`의 기록과 관계없이 이번에 지정한 기준을 적용합니다. 공백이 제한과 같으면 통과합니다.

```sh
python3 incident_to_promtool.py compare-bundle demo/generated/payment-baseline.zip \
  --after demo/after.rules.yml --bundle-max-gap 29s \
  --json-report demo/generated/payment-coverage.json \
  --junit-report demo/generated/payment-coverage.xml
```

이 예제에서 수정 룰은 체크포인트 두 개를 충족합니다. 원본 표본의 `30s` 간격이 `29s` 제한을 넘겨 비교는 `1`로 종료합니다. 표본 검사에 실패해도 유효한 번들의 룰 비교를 실행하고 리포트를 생성합니다. 매니페스트가 없거나 원본 파일을 검증할 수 없으면 입력 오류 `2`로 처리합니다.

표본 검사 옵션을 지정하면 JSON에 전체 판정 `passed`와 번들별 결과 `checks`를 담은 `bundle_coverage`가 추가됩니다. 선택한 검사에 따라 `max_gap_ms`에 간격 제한을, `required_metrics`에 필수 메트릭 이름 목록을 기록합니다. `checks`의 각 항목에는 ZIP 경로 `path`와 `inspect` 형식의 `coverage`가 있습니다. JUnit XML은 간격과 메트릭 누락 판정을 `Bundle sample coverage` 스위트에 기록합니다. [기준 번들로 PR 검사](ci.md#기준-번들로-pr-검사)

### 번들별 표본 검사 정책

`compare-bundle --bundle-coverage-policy PATH`는 ZIP마다 다른 표본 검사 기준을 적용합니다. JSON의 `schema_version`은 `1`입니다. `checks`에 비교할 ZIP을 각각 한 번씩 적고 `source`는 명령에 적은 경로와 정확히 맞춥니다. ZIP 하나를 비교할 때는 `source`를 생략할 수 있습니다. 각 검사에 양수 기간 `max_gap`, 비어 있지 않은 메트릭 이름 목록 `required_metrics` 중 하나 이상을 지정합니다. 원본 표본의 공백이 모두 `max_gap` 이하면 간격 검사를 통과합니다. 정책에서 ZIP을 빠뜨리거나 중복해 적거나 비교 대상에 없는 ZIP을 적으면 입력 오류 `2`로 처리합니다.

위의 `payment-baseline.zip`을 먼저 만들고, 같은 결제 데이터를 사용하는 타임라인 예제 번들을 추가합니다.

```sh
python3 incident_to_promtool.py bundle demo/timing.incident.json \
  --matrix demo/incident.matrix.json --output demo/generated/payment-timing.zip

cat > demo/generated/payment-coverage.policy.json <<'JSON'
{
  "schema_version": 1,
  "checks": [
    {"source": "demo/generated/payment-baseline.zip", "max_gap": "30s", "required_metrics": ["payment_http_requests_total"]},
    {"source": "demo/generated/payment-timing.zip", "max_gap": "45s"}
  ]
}
JSON

python3 incident_to_promtool.py compare-bundle \
  demo/generated/payment-baseline.zip demo/generated/payment-timing.zip \
  --after demo/after.rules.yml \
  --bundle-coverage-policy demo/generated/payment-coverage.policy.json \
  --json-report demo/generated/payment-policy-review.json
```

두 ZIP 모두 정책을 통과합니다. 두 번째 ZIP의 `max_gap`을 `29s`로 바꾸면 해당 ZIP의 표본 검사만 실패하고 비교는 `1`로 종료합니다. 새 JSON 리포트 경로로 다시 실행하면 룰 비교 결과와 실패한 검사를 함께 확인할 수 있습니다.

표본 검사는 `--bundle-coverage-policy`와 공통 옵션(`--bundle-max-gap`, `--bundle-require-metric`) 중 한 방식으로 설정합니다. 발화 시간 검사는 함께 실행할 수 있습니다. 파일 비교의 상대 경로는 현재 디렉터리를 기준으로 합니다. Git 비교는 `--bundle-ref`의 정책과 ZIP을 읽으며, 경로는 저장소 루트 기준입니다. JSON의 `bundle_coverage.policy`에 정책 경로 `path`, 파일 바이트의 `sha256`, Git에서 읽었을 때의 `commit`이 들어갑니다. 각 번들이 적용받은 기준은 `bundle_coverage.checks`의 해당 `coverage`에서 확인합니다.

GitHub Actions는 `before-ref`에서 ZIP과 정책을 읽습니다. 아래 예제에서는 두 ZIP과 정책을 기준 커밋의 `tests/fixtures/` 아래에 보관하고 정책의 `source`를 `bundles`에 적은 경로와 맞춥니다. `bundle-coverage-policy`와 공통 입력(`bundle-max-gap`, `bundle-required-metrics`) 중 한 방식을 선택합니다.

```yaml
- name: Compare alert rules and bundle coverage policy
  id: compare
  uses: cynkai/incident-to-promtool@v0.25.0
  with:
    bundles: |
      tests/fixtures/payment-baseline.zip
      tests/fixtures/payment-timing.zip
    rule-files: demo/after.rules.yml
    bundle-coverage-policy: tests/fixtures/payment-coverage.policy.json
```
