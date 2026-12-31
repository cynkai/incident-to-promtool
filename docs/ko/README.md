# Incident to Promtool 사용 가이드

과거 장애의 표본과 기준 룰로 `promtool` 테스트를 만들고, 룰을 바꾸기 전에 같은 표본으로 확인하는 방법입니다. 설치와 첫 실행은 [README](../../README.md)에 있습니다.

| 하려는 일 | 문서 |
| --- | --- |
| 테스트 기록, ZIP 공유, 라벨 값 가리기 | [장애 기록으로 promtool 테스트 만들기](record.md) |
| 예제로 먼저 실행 | [결제 장애 예제 실행](payment-demo.md) |
| 룰 변경 전후와 여러 후보 비교, JSON·JUnit 리포트 | [룰 변경 전후 비교](compare.md) |
| 발화·해제 기한, 오탐, 재발화와 동시 발화 제한 | [알람 발화 타임라인](timeline.md) |
| PR에서 자동으로 검사 | [GitHub Actions에서 PR 검사](ci.md) |
| 렌더링한 `PrometheusRule` 검사 | [Kubernetes PrometheusRule로 테스트](kubernetes.md) |
| 내 서버에서 시계열 캡처, 인증, 표본 간격 확인 | [내 Prometheus로 실행](capture.md) |
| 캡처와 룰을 ZIP으로 묶고 검증 | [장애 재현 번들](bundles.md) |

Alertmanager 라우팅 검사는 [영문 문서](../routing.md)에 있습니다.

## 실제 변경에 적용하기

최근에 고친 알람 하나로 시작하세요. 기존 룰에서는 기대 동작 검사가 실패하고 수정한 룰에서는 통과하는지 확인한 뒤, 생성된 테스트를 룰 변경 PR에 넣어보세요. CI에서는 `promtool test rules incident.test.yml`을 실행하면 됩니다. 테스트와 번들에는 캡처한 메트릭 값과 라벨, 알람 주석이 들어 있으므로 커밋 전에 저장소 접근 범위에 맞는 데이터인지 확인하세요. [Prometheus 룰 테스트 문서](https://prometheus.io/docs/prometheus/latest/configuration/unit_testing_rules/)
