# GitHub Actions에서 PR 검사

- [CI 결과를 로컬에서 재현](#ci-결과를-로컬에서-재현)
- [PR에서 최초 발화 지연 검사](#pr에서-최초-발화-지연-검사)
- [발화 지연 정책](#발화-지연-정책)
- [PR에서 새 번들 검증](#pr에서-새-번들-검증)
- [기준 번들로 PR 검사](#기준-번들로-pr-검사)

테스트 파일과 룰을 커밋한 뒤 PR 워크플로에 액션을 추가합니다. 기본 PR 체크아웃에서 읽은 동일한 테스트 파일을 적용해 GitHub가 만든 머지 후보(`HEAD`)와 그 첫 부모(`HEAD^1`)를 비교합니다. 두 커밋이 로컬 Git 이력에 있도록 전체 이력을 가져옵니다.

```yaml
name: Alert rule review
on:
  pull_request:
permissions:
  contents: read
jobs:
  compare:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v6
        with:
          fetch-depth: 0
          persist-credentials: false
      - name: Compare alert rules
        id: compare
        uses: cynkai/incident-to-promtool@v0.25.0
        with:
          fixtures: |
            tests/fixtures/payment.test.yml
            tests/fixtures/checkout.test.yml
          rule-files: |
            prometheus/payment.rules.yml
            prometheus/checkout.rules.yml
```

테스트 파일을 하나 검사하면 `fixture`, 여러 개 검사하면 `fixtures`를 사용합니다. 테스트 파일은 `repo-path` 기준 경로이며 `fixtures`에서는 한 줄에 하나씩 적습니다. 두 커밋의 룰 경로가 같으면 `rule-files`에 저장소 루트 기준으로 한 줄에 하나씩 적습니다.

파일 이동이나 분할·병합을 비교할 때는 `fixture` 또는 `fixtures`와 함께 `before-rule-files`와 `after-rule-files`를 모두 지정합니다. 공통 `rule-files`와 커밋별 목록 중 한 방식을 선택합니다. 각 목록에는 저장소 루트 기준 경로를 한 줄에 하나씩 적습니다. 위 비교 단계의 `with`를 아래와 같이 바꿀 수 있습니다.

```yaml
with:
  fixture: tests/fixtures/payment.test.yml
  fixture-ref: 'HEAD^1'
  before-rule-files: |
    prometheus/payment.rules.yml
  after-rule-files: |
    prometheus/payment/alerts.yml
    prometheus/payment/recording.yml
```

| 선택 입력 | 기본값과 용도 |
| --- | --- |
| `repo-path` | `.`. 체크아웃한 Git 저장소 경로 |
| `rule-format` | `prometheus`. 렌더링된 `PrometheusRule`은 `kubernetes`. 번들에 담긴 기준 룰을 사용할 때는 수정 룰에만 적용합니다. |
| `before-ref`, `after-ref` | `HEAD^1`, `HEAD`. 다른 Git ref를 쓰려면 두 커밋을 미리 가져옵니다. |
| `fixture-ref` | `fixture` 또는 `fixtures`에서 사용합니다. 기본은 작업 트리이며, PR 기준 커밋의 테스트를 쓰려면 `with`에 `fixture-ref: 'HEAD^1'`을 지정합니다. |
| `capture-summaries` | `fixture` 또는 `fixtures`에서 사용합니다. v1 캡처 요약 경로를 테스트 파일과 같은 순서로 한 줄에 하나씩 지정합니다. `fixture-ref`를 쓰면 같은 커밋의 저장소 루트 기준 경로를 사용합니다. |
| `archive-working-inputs` | 기본값 `'false'`. `fixture-ref`를 생략한 작업 트리 비교에서 `'true'`로 설정하면 원본 입력 ZIP 경로를 `fixture-inputs-archive-path`로 제공합니다. |
| `gate` | `strict`. 체크포인트 중 새로 실패한 항목만 판정에 반영하려면 `gate: regressions`를 지정합니다. |
| `alert-coverage` | 기본값은 꺼짐입니다. [경보 이름 검사](compare.md#경보-이름-변경과-테스트-누락-검사)를 켜려면 `referenced`, `all`, `positive` 중 하나를 지정합니다. |
| `annotations` | 기본값 `'true'`. GitHub Checks에 표시하는 오류 주석을 끄려면 `'false'`로 지정합니다. |
| `promtool-path` | 생략하면 Linux x64에서 고정된 Promtool 3.11.0을 설치합니다. 기존 실행 파일은 작업 디렉터리 기준 경로나 `PATH`에 있는 명령으로 지정합니다. |

`kubernetes` 모드나 `alert-coverage`를 사용하면 액션이 PyYAML 6.0.3을 격리된 가상 환경에 설치합니다. `alert-coverage`를 지정하면 `steps.compare.outputs.alert-coverage-passed`에 문자열 `true` 또는 `false`로 결과를 제공합니다.

완료된 비교는 실행 요약을 남기며 `steps.compare.outputs.report-path`로 Markdown 경로, `steps.compare.outputs.json-report-path`로 JSON 경로, `steps.compare.outputs.junit-report-path`로 JUnit XML 경로, `steps.compare.outputs.newly-failed`로 새로 실패한 체크포인트 수(문자열)를 제공합니다. 게이트를 통과하지 못해도 이 출력들은 제공됩니다. 입력이나 실행 오류는 단계 로그에만 표시됩니다.

비교 리포트가 단계 요약의 남은 공간을 넘으면 변경 전후의 체크포인트 일치 건수와 실행한 게이트의 판정을 요약합니다. 자세한 진단은 `report-path`의 전체 Markdown에서 확인할 수 있습니다.

GitHub Checks의 오류 주석은 어떤 장애로 실패를 재현했는지 보여줍니다. 예를 들어 결제 경보가 다시 울리지 않으면 해당 테스트 파일이나 ZIP의 주석에 `PaymentErrorsHigh`, 테스트 그룹, 검사 시점과 promtool의 기대값·관측값이 표시됩니다. 발화 시간 검사는 허용 시간과 관측 결과를, 표본 검사는 공백 구간이나 누락된 메트릭을 표시합니다. 경보 이름 검사는 누락된 룰이나 체크포인트를 표시합니다. 한 단계에 최대 10개를 표시하며, 여러 종류의 검사가 실패하면 각 종류의 실패를 먼저 하나씩 보여줍니다. `gate: regressions`에서는 체크포인트 중 새로 실패한 항목에만 주석을 달며, 다른 검사의 실패는 계속 표시합니다.

게이트가 실패한 경우에도 후속 단계에서 JSON을 읽으려면 해당 단계에 `if: ${{ always() && steps.compare.outputs.json-report-path != '' }}`를 지정합니다. JUnit XML에는 같은 조건에서 `junit-report-path`를 사용합니다.

## CI 결과를 로컬에서 재현

실패한 비교의 실행 요약과 Markdown 보고서에는 **Reproduce locally**가 표시됩니다. 명령에는 CI에서 실제로 읽은 기준·수정 커밋 SHA, 검사한 장애 목록, 룰과 정책 옵션이 들어갑니다. 규칙 저장소의 로컬 복제본에 해당 커밋이 있어야 합니다. PR의 머지 커밋으로 검사했다면 그 커밋이 포함된 Git ref도 가져옵니다. 로컬에는 CI와 같은 버전의 CLI와 `promtool`을 준비합니다. 액션이 기본 설치하는 `promtool`은 3.11.0입니다. [CLI 설치](../record.md#install-the-cli-from-github)

비교가 완료되면 성공·실패 모두 `replay-script-path` 출력으로 같은 검사를 실행할 POSIX 셸 스크립트가 제공됩니다. 위 비교 단계 다음에 아래 단계를 추가하면 GitHub Actions 실행 화면에서 스크립트와 보고서를 내려받을 수 있습니다. 마지막 줄은 아래에서 설명하는 입력 보관 옵션을 켰을 때 생성되는 ZIP 경로입니다.

```yaml
- name: Save incident replay
  if: ${{ always() && steps.compare.outputs.replay-script-path != '' }}
  uses: actions/upload-artifact@v4
  with:
    name: incident-replay
    path: |
      ${{ steps.compare.outputs.replay-script-path }}
      ${{ steps.compare.outputs.json-report-path }}
      ${{ steps.compare.outputs.fixture-inputs-archive-path }}
```

아티팩트를 풀고 규칙 저장소에서 아래 명령을 실행합니다. `bundle`과 `fixture-ref`로 지정한 파일은 스크립트에 기록된 커밋에서 읽습니다. 작업 트리 입력은 함께 보관한 `working-inputs.zip`에서 읽습니다. 입력 보관 옵션을 생략한 경우에는 CI에서 사용한 파일들을 같은 경로에 준비하고 같은 저장소 하위 디렉터리에서 실행합니다.

```sh
sh /path/to/replay.sh
```

로컬 JSON과 JUnit도 저장하려면 `sh /path/to/replay.sh --json-report local.json --junit-report local.xml`처럼 새 출력 경로를 넘깁니다. `promtool` 실행 파일을 직접 지정하려면 `--promtool /path/to/promtool`을 사용합니다.

CLI에서 같은 검사를 구성하려면 작업 트리의 `compare` 명령에 `--fixture-inputs-sha256=record --json-report review.json`을 추가합니다. 이후 실행에 `--fixture-inputs-sha256=<해시>`를 주면 JSON의 `fixture_inputs_sha256`과 같은 입력인지 검사합니다. 해시는 입력 순서와 파일 바이트를 반영하므로 공백만 바뀐 파일도 구분합니다. Git에 고정된 fixture에는 `--fixture-ref`를 사용합니다.

### CI에서 생성한 입력까지 보관하기

예를 들어 PR 워크플로가 `generated/payment.test.yml`을 만들었다면, 비교 단계의 `with`를 다음처럼 설정합니다. 위의 아티팩트 업로드 단계가 스크립트와 ZIP을 함께 보관합니다.

```yaml
with:
  fixture: generated/payment.test.yml
  capture-summaries: generated/payment.capture.json
  rule-files: prometheus/payment.rules.yml
  archive-working-inputs: 'true'
```

다운로드한 `replay.sh`와 `working-inputs.zip`을 같은 디렉터리에 두고 규칙 저장소에서 스크립트를 실행합니다. 스크립트는 ZIP 안의 테스트, 지정한 캡처 요약과 타이밍 정책을 읽어 CI에서 기록한 SHA-256을 확인합니다. 로컬에 `generated/` 디렉터리가 없어도 되고, 같은 이름으로 작업 중인 파일이 있어도 그대로 보존됩니다. Windows에서 Linux CI의 경로를 그대로 재현하려면 WSL의 CLI와 `promtool`을 사용합니다. ZIP에는 실제 시계열 값과 라벨이 들어가므로, 업로드할 때는 해당 장애 데이터를 공유할 수 있는 워크플로에서 사용합니다.

CLI에서 파일별 해시가 있는 `review.json`과 원본 입력을 가지고 있다면 다음처럼 새 ZIP을 만들 수 있습니다. `--base-dir DIR`로 보고서에 기록된 상대 경로의 기준을 지정할 수 있습니다. 기록 이후 파일이 달라지거나 누락되면 명령은 종료 코드 `2`를 반환합니다.

```sh
incident-to-promtool pack-inputs review.json --output working-inputs.zip
```

직접 비교하려면 원래의 `compare` 명령에 `--fixture-inputs-archive /path/to/working-inputs.zip`을 추가합니다. 테스트·캡처 요약·정책의 인자에는 기록 당시의 경로와 순서를 사용합니다. 특정 실행의 보고서와도 대조하려면 `--fixture-inputs-manifest /path/to/review.json`을 함께 지정합니다.

### 복원해야 할 입력 파일 찾기

작업 트리를 사용한 새 비교 보고서는 `fixture_inputs`에 테스트 파일, 캡처 요약, 타이밍 정책의 역할·경로·SHA-256을 기록합니다. 내려받은 `review.json`으로 로컬 파일만 점검하려면 아래 명령을 실행합니다. Git과 promtool 없이도 실행할 수 있습니다.

```sh
incident-to-promtool verify-inputs /path/to/review.json
```

상대 입력 경로의 기준은 명령을 실행한 디렉터리입니다. 다른 곳에서 실행할 때는 `--base-dir ./checkout/oncall`처럼 CI가 사용했던 작업 디렉터리를 지정합니다. 모두 일치하면 검사 건수와 전체 해시를 표시하고 `0`으로 종료합니다. 누락·변경·읽기 오류가 있으면 종료 코드는 `2`이며, 복원할 파일을 역할과 경로로 최대 10개까지 표시하고 나머지 건수를 알려줍니다.

예를 들어 `payment.test.yml`에 빈 줄이 추가되고 `summary.json`이 빠졌다면 같은 실행에 `changed fixture #1 'payment.test.yml'`와 `missing capture summary #1 'summary.json'`이 함께 표시됩니다.

CI가 생성한 `replay.sh`와 복사 가능한 재실행 명령에도 파일별 해시가 들어갑니다. 직접 `compare`를 호출할 때는 `--fixture-inputs-manifest /path/to/review.json`을 더하면 같은 진단을 받습니다. 해시 검사는 명령에 지정한 입력의 역할·순서·바이트를 대조하므로 다른 디렉터리에서도 사용할 수 있습니다. 타이밍 정책에 `source`를 지정했다면 그 경로와 명령의 테스트 경로가 일치해야 합니다. 전체 해시만 들어 있는 이전 보고서는 기존 `--fixture-inputs-sha256=<해시>`로 검사할 수 있습니다.

## PR에서 최초 발화 지연 검사

`timeline-alertname`, `timeline-end`와 함께 최초 발화 지연(`timeline-max-delay`), 오탐 검사(`timeline-quiet-through`), 발화 기한(`timeline-fire-by`), 해제 기한(`timeline-resolve-by`), 재발화 한도(`timeline-max-refires`), [동시 발화 한도](timeline.md#동시에-발화하는-경보-수-제한)(`timeline-max-firing-instances`), [고유 인스턴스 한도](timeline.md#장애-전체의-고유-경보-인스턴스-수-제한)(`timeline-max-distinct-instances`) 중 하나 이상을 설정합니다. `fixture` 또는 `fixtures`에서는 `timeline-fixture`, `bundle` 또는 `bundles`에서는 `timeline-bundle`로 대상을 선택합니다. 입력이 하나면 그 파일을 기본으로 선택합니다. 여러 개면 해당 선택 옵션이 필요합니다. 선택할 때는 입력에 적은 경로를 그대로 사용합니다.

체크포인트 검사에서 읽은 테스트와 룰을 사용해 `0s`부터 `timeline-end`까지 발화 상태를 관측합니다. `timeline-end`는 선택한 테스트의 평가 간격에 맞춥니다. 선택한 체크포인트 게이트(`strict` 또는 `regressions`)와 지정한 타임라인 조건을 모두 통과하면 단계가 성공합니다.

```yaml
with:
  fixture: tests/fixtures/payment.test.yml
  fixture-ref: 'HEAD^1'
  capture-summaries: |
    tests/fixtures/payment.capture.json
  rule-files: |
    prometheus/payment.rules.yml
  timeline-alertname: PaymentErrorsHigh
  timeline-end: '10m'
  timeline-max-delay: '0s'
  timeline-fire-by: '7m'
```

Markdown은 체크포인트 결과와 발화 타임라인을 함께 보여줍니다. JSON의 `timeline`에는 발화 타임라인과 지정한 발화 조건의 판정을 담고, 최상위 `gate`는 체크포인트 판정을 담습니다. JUnit XML에는 `Alert firing delay` 스위트가 추가되며 타임라인 검사 하나당 테스트 케이스 하나가 전체 검사 수에 반영됩니다.

발화 검사를 켜면 `steps.compare.outputs.timeline-passed`에 발화 조건 전체의 통과 여부를 문자열 `true` 또는 `false`로 제공합니다. 게이트가 실패해도 이 값을 읽을 수 있습니다. `newly-failed`는 새로 실패한 체크포인트 수입니다.

## 발화 지연 정책

여러 알람이나 장애를 함께 검사할 때는 CLI의 `compare`, `compare-candidates`, `compare-bundle`에 `--timeline-policy PATH`를 지정합니다. GitHub Action 입력은 `timeline-policy`입니다. 정책 방식과 위의 개별 시간 조건 옵션 중 하나를 선택합니다.

아래 `tests/fixtures/payment-timing.json`은 두 결제 장애의 테스트 파일에서 같은 `PaymentErrorsHigh` 알람을 검사합니다.

```json
{
  "schema_version": 1,
  "checks": [
    {"source": "tests/fixtures/payment-timeout.test.yml", "alertname": "PaymentErrorsHigh", "end": "10m", "max_delay": "0s", "fire_by": "7m"},
    {"source": "tests/fixtures/payment-peak.test.yml", "alertname": "PaymentErrorsHigh", "end": "10m", "fire_by": "7m", "max_refires": 0, "max_firing_instances": 1, "max_distinct_instances": 3}
  ]
}
```

입력이 하나면 `source`를 생략할 수 있습니다. 여러 개면 각 검사에 명령이나 액션에 지정한 테스트 또는 ZIP 경로를 그대로 적습니다. 같은 `source`와 `alertname`도 `match_labels`가 다르면 여러 번 검사할 수 있습니다. 예를 들어 `"match_labels": {"region": "east"}`로 동부를 지정합니다. 각 검사에는 `max_delay`, `quiet_through`, `fire_by`, `resolve_by`, `max_refires`, `max_firing_instances`, `max_distinct_instances` 중 하나 이상을 지정합니다.

`max_refires`, `max_firing_instances`, `max_distinct_instances`에는 0 이상의 정수를 사용합니다. [동시 발화 한도](timeline.md#동시에-발화하는-경보-수-제한)나 [고유 인스턴스 한도](timeline.md#장애-전체의-고유-경보-인스턴스-수-제한)가 0이면 `fire_by`, `resolve_by`, `max_delay`, `max_refires`와 함께 지정할 수 없습니다.

`end`는 해당 테스트의 평가 시점에 맞추고 발화·해제 기한은 `end` 이하로 지정합니다. [오탐 검사](timeline.md#체크포인트-사이의-오탐-검사)의 `quiet_through`는 `end` 이하여야 하며 `fire_by`와 함께 사용하면 `fire_by`보다 빨라야 합니다. `max_delay`에는 `0s`도 사용할 수 있습니다. 전체 정책은 룰 버전마다 최대 10,000개의 평가 시점을 사용할 수 있습니다.

`compare`에서 `--fixture-ref`를 사용하면 그 커밋에서 정책을 읽습니다. Git의 `compare-bundle`은 `--bundle-ref`에서, Action의 번들 비교는 `before-ref`에서 정책을 읽습니다. 이때 정책과 `source` 경로는 저장소 루트 기준입니다. 나머지 경우에는 로컬 파일 경로를 사용합니다.

두 테스트 파일과 정책을 기준 커밋에 보관한 뒤 실행합니다.

```sh
python3 incident_to_promtool.py compare \
  tests/fixtures/payment-timeout.test.yml tests/fixtures/payment-peak.test.yml \
  --before-ref 'HEAD^1' --after-ref HEAD --rule-file prometheus/payment.rules.yml \
  --fixture-ref 'HEAD^1' --timeline-policy tests/fixtures/payment-timing.json \
  --json-report review-policy.json
```

위 PR 워크플로의 비교 단계에도 같은 경로를 지정할 수 있습니다.

```yaml
- name: Compare alert rules and timing policy
  id: compare
  uses: cynkai/incident-to-promtool@v0.25.0
  with:
    fixtures: |
      tests/fixtures/payment-timeout.test.yml
      tests/fixtures/payment-peak.test.yml
    fixture-ref: 'HEAD^1'
    rule-files: |
      prometheus/payment.rules.yml
    timeline-policy: tests/fixtures/payment-timing.json
```

JSON의 `timeline_policy`에는 정책 경로 `path`, 읽은 파일 바이트의 `sha256`, 커밋에서 읽었을 때의 `commit`, 정책 전체 판정 `passed`, 검사별 타임라인 `checks`가 들어갑니다. 각 검사 결과는 단일 `timeline`과 같은 구조를 사용합니다. `timeline-passed`는 모든 정책 검사의 통과 여부입니다. JUnit의 `Alert firing delay` 스위트에는 정책 검사마다 테스트 케이스 하나가 들어갑니다. 단계가 성공하려면 체크포인트 검사와 정책 검사가 모두 통과해야 합니다.

## PR에서 새 번들 검증

아래 `verify-bundle` 액션은 PR 커밋의 `incidents/` 아래에서 장애 재현 ZIP을 찾아 각 파일의 해시와 최대 표본 간격 `45s`를 검사합니다. 새 ZIP을 커밋하면 같은 검사가 자동으로 적용되며 결과는 GitHub Actions 실행 요약에 표시됩니다.

```yaml
name: Verify incident bundles
on: pull_request
permissions:
  contents: read
jobs:
  verify:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v6
      - id: verify
        uses: cynkai/incident-to-promtool/verify-bundle@v0.25.0
        with:
          bundle-dir: incidents
          bundle-max-gap: '45s'
          summary-max-bundles: 10
      - uses: actions/upload-artifact@v4
        if: ${{ always() && steps.verify.outputs.json-report-path != '' }}
        with:
          name: bundle-verification
          path: |
            ${{ steps.verify.outputs.report-path }}
            ${{ steps.verify.outputs.json-report-path }}
            ${{ steps.verify.outputs.junit-report-path }}
```

디렉터리 전체 검사는 기본 체크아웃의 `HEAD`만으로 실행됩니다. PR에서 추가하거나 변경한 ZIP만 검사하려면 위 체크아웃 단계의 `with`에 `fetch-depth: 2`를, 검증 단계의 `with`에 `changed-since: 'HEAD^1'`을 추가합니다. 기본 PR 체크아웃에서 `HEAD`는 머지 후보 커밋이고 첫 번째 부모는 기준 브랜치 커밋입니다. [디렉터리 검사 기준과 CLI 예제](bundles.md#git-디렉터리에서-번들-찾기)

번들에 저장된 룰로 테스트까지 실행하려면 검증 단계의 `with`에 `replay: 'true'`를 추가하세요. 러너의 `PATH`에 `promtool`을 설치하거나 `promtool-path`에 실행 파일 경로를 지정합니다. 기본 해시 검사와 표본 검사에는 `promtool`이 필요하지 않습니다.

다른 커밋을 검사하려면 `bundle-ref`에 로컬에 있는 ref를 지정합니다. 저장소를 하위 디렉터리에 체크아웃했다면 `repo-path`에 해당 경로를 지정합니다. 특정 ZIP 목록을 검사하려면 `bundles`에 저장소 루트 기준 경로를 한 줄에 하나씩 적습니다. `bundle-dir`와 `bundles` 중 하나를 선택합니다.

필수 메트릭은 `bundle-required-metrics`에 한 줄에 하나씩 적습니다. ZIP마다 기준이 다르면 `bundle-coverage-policy`에 정책 경로를 지정합니다. 액션은 ZIP과 정책을 같은 커밋에서 읽습니다. [번들별 표본 검사 정책](bundles.md#번들별-표본-검사-정책)

`summary-max-bundles`는 단계 요약에 표시할 최대 ZIP 수입니다. 기본값은 `25`이고 위 예제처럼 양의 정수로 바꿀 수 있습니다. 검사한 ZIP 수가 설정값 이하이고 전체 Markdown을 추가해도 단계 요약이 1 MiB 이하이면 리포트를 그대로 표시합니다. 한도를 넘으면 전체 판정 건수와 함께 실패한 ZIP부터 보여주고, 남은 공간에 통과한 ZIP을 표시합니다. 각 그룹에서는 원래 검사 순서를 유지합니다. [GitHub 단계 요약 한도](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-commands#step-isolation-and-limits)

기본적으로 액션은 실패한 ZIP마다 오류 주석(annotation)을 하나씩, 한 번에 최대 10개까지 표시합니다. 워크스페이스 안에 체크아웃한 저장소에서는 주석에 해당 ZIP의 경로도 지정합니다. 검증 단계의 `with`에 `annotations: 'false'`를 넣으면 주석을 끌 수 있습니다.

`passed` 출력은 모든 ZIP이 통과하면 문자열 `true`, 하나라도 실패하면 `false`입니다. 요약에서 줄여 표시한 긴 경로와 진단 문구는 `report-path`에서 전문을 확인할 수 있습니다. 위 업로드 단계는 검증이 실패해도 전체 Markdown, JSON, JUnit XML을 보관합니다. 잘못된 정책이나 Git ref로 검사를 시작할 수 없으면 단계 로그에서 원인을 확인할 수 있습니다.

## 기준 번들로 PR 검사

기준 커밋에 장애 번들 ZIP이 있으면 각 ZIP의 테스트와 기준 룰을 적용할 수 있습니다. 기준 커밋과 후보 커밋을 모두 읽을 수 있게 체크아웃 단계에 `fetch-depth: 0`을 지정합니다. 아래 비교 단계는 두 번들의 표본 간격과 결제 번들의 최초 발화 지연을 검사합니다. [PR 비교 워크플로](#github-actions에서-pr-검사)

```yaml
- name: Compare alert rules from bundles
  id: compare
  uses: cynkai/incident-to-promtool@v0.25.0
  with:
    bundles: |
      tests/fixtures/payment-baseline.zip
      tests/fixtures/checkout-baseline.zip
    rule-files: |
      prometheus/payment.rules.yml
      prometheus/checkout.rules.yml
    timeline-alertname: PaymentErrorsHigh
    timeline-end: '10m'
    timeline-max-delay: '0s'
    timeline-bundle: tests/fixtures/payment-baseline.zip
    bundle-max-gap: '30s'
```

ZIP 하나를 비교할 때는 `bundle`, 여러 개면 `bundles`에 한 줄에 하나씩 경로를 적습니다. 비교에는 `bundle`, `bundles`, `fixture`, `fixtures` 중 하나를 선택합니다. 번들 비교에서는 ZIP을 `before-ref`(기본 `HEAD^1`)에서 읽고, `rule-files`에 지정한 공통 수정 룰을 `after-ref`(기본 `HEAD`)에서 읽습니다. 두 경로는 저장소 루트 기준이며, 룰 파일은 수정 커밋에 있으면 됩니다. [장애 재현 번들](bundles.md)

`bundle`과 `bundles`에는 `bundle-max-gap`과 `bundle-required-metrics`를 각각 또는 함께 지정할 수 있습니다. 필수 메트릭 이름은 `bundle-required-metrics`에 한 줄에 하나씩 적습니다. 모든 ZIP에 같은 기준을 적용하며, `steps.compare.outputs.bundle-coverage-passed`에 전체 판정을 문자열 `true` 또는 `false`로 제공합니다. 표본 간격이나 필수 메트릭 검사로 단계가 실패해도 비교 리포트와 이 출력을 읽을 수 있습니다. [번들의 표본 간격 검사](bundles.md#번들의-표본-간격-검사)

ZIP마다 기준이 다르면 대신 `bundle-coverage-policy`에 정책 파일 경로를 지정합니다. [번들별 표본 검사 정책](bundles.md#번들별-표본-검사-정책)

현재 PR의 기준 룰을 사용하려면 `bundle` 또는 `bundles`와 함께 `before-rule-files`와 `after-rule-files`를 모두 지정합니다. ZIP과 기준 룰은 `before-ref`, 수정 룰은 `after-ref`에서 읽습니다. 두 룰 목록은 저장소 루트 기준으로 한 줄에 하나씩 적습니다. 두 목록을 제공하는 방식과 ZIP에 담긴 기준 룰을 쓰는 `rule-files` 방식 중 하나를 선택합니다.

```yaml
with:
  bundle: tests/fixtures/payment-baseline.zip
  before-rule-files: |
    prometheus/payment.rules.yml
  after-rule-files: |
    prometheus/payment/alerts.yml
    prometheus/payment/recording.yml
  bundle-required-metrics: |
    payment_http_requests_total
  gate: regressions
```
