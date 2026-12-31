# Kubernetes PrometheusRule로 테스트

Kubernetes 모드에는 PyYAML이 필요합니다. 아래 명령은 Python 가상 환경에서 실행할 수 있습니다. Helm 차트는 먼저 `helm template`으로 렌더링합니다.

```sh
python3 -m pip install 'PyYAML>=6,<7'
mkdir -p demo/generated
python3 incident_to_promtool.py export-rules demo/kubernetes/after.yml \
  --output-dir demo/generated/native
python3 incident_to_promtool.py demo/demo.json --matrix demo/incident.matrix.json \
  --rule-file demo/generated/native/rules-1.yml --output demo/generated/kubernetes.test.yml
python3 incident_to_promtool.py compare demo/generated/kubernetes.test.yml \
  --rule-format kubernetes --before demo/kubernetes/before.yml \
  --after demo/kubernetes/after.yml > demo/generated/kubernetes-review.md
```

`export-rules`의 출력 디렉터리는 새 경로여야 하며 상위 디렉터리는 미리 만듭니다. 입력에 등장하는 순서대로 리소스 하나당 `rules-1.yml`, `rules-2.yml` 형식의 `promtool` 룰 파일이 생성됩니다. 의존하는 기록 룰이 있으면 해당 매니페스트도 입력으로 제공하고, 테스트를 생성할 때 필요한 출력 파일을 `--rule-file`로 하나씩 지정하세요.

렌더링된 다중 문서 YAML, Kubernetes `v1/List`, `monitoring.coreos.com/v1`의 `PrometheusRuleList`를 읽을 수 있습니다. 같은 입력에 들어 있는 다른 종류의 리소스는 건너뜁니다. Git 커밋 간 비교에도 `--rule-format kubernetes`를 추가하고 `--rule-file`에 매니페스트 경로를 지정합니다.

검토를 통과한 후보와 배포용 매니페스트를 대조하려면 `export-candidate passing-rules.zip --check-current --expect candidate --rule-format kubernetes --against rendered.yml`을 실행하세요. 보고서에는 매니페스트 경로, 1부터 시작하는 문서·목록 항목 번호, 리소스에 기재된 네임스페이스와 이름이 표시됩니다. 비교 대상은 재생 때와 같은 방식으로 `spec.groups`에서 생성한 네이티브 YAML입니다. Kustomize는 룰 내부 키 순서를 바꿀 수 있으므로 최초 재생과 배포 검사에 모두 `kustomize build` 결과를 사용하세요. 공개 예제에서는 `metadata.resourceVersion`이 바뀐 재배포가 통과하고 `for: 2m`을 `4m`으로 바꾼 룰은 `drifted`로 판정됩니다. [재현 명령과 Action 설정](../kubernetes.md#verify-a-rendered-prometheusrule)

배포에서 경보가 빠지고 ConfigMap만 남으면 `--check-current`는 종료 코드 1과 `drifted` 보고서를 반환합니다. `manifests_without_rules`에서 어떤 입력 파일에 룰이 없었는지 확인하고, 같은 입력으로 `--diff`를 실행해 후보의 네이티브 룰을 복원할 수 있습니다. 내용이 완전히 비었거나 YAML이 깨져 있으면 입력 오류인 종료 코드 2를 반환합니다. [삭제된 경보의 보고서](../../demo/kubernetes/removed-rule.md)

여러 룰 중 어떤 경보가 빠졌는지 확인하려면 `--compare-rule-names candidate`를 추가하세요. 이름별 개수를 모든 파일과 그룹에 걸쳐 합산하므로, 중간 경보가 삭제돼 뒤쪽 룰의 위치가 바뀌어도 남아 있는 룰을 구분할 수 있습니다. JSON의 `rule_names.changes`에는 이름, 종류, 보관된 개수와 현재 개수가 기록됩니다. [결제 경보 하나가 빠진 예제](../../demo/kubernetes/missing-alert-name.md)

같은 이름의 룰에서 무엇이 바뀌었는지는 `--compare-rule-fields candidate`로 확인하세요. 그룹·종류·이름이 양쪽에서 하나씩 일치하면 PromQL 표현식과 경보 대기 시간의 이전 값과 현재 값을 표시합니다. 이 조합이 중복되거나 한쪽에 없으면 양쪽 개수를 표시합니다. [결제 경보의 임계값과 대기 시간이 바뀐 예제](../../demo/kubernetes/changed-rule-fields.md)

같은 검사로 라벨과 경보 주석의 변경도 키별로 볼 수 있습니다. 예제에서 두 룰 모두 5분 30초에 발화하지만, 수정된 룰은 `severity="warning"`과 런북 URL을 내보내 7분 시점의 기대값과 달랐습니다. 그룹 라벨과 룰 라벨에 같은 키가 있으면 룰에 지정된 값을 비교합니다. [경보 등급과 대응 안내가 바뀐 예제](../../demo/kubernetes/changed-rule-metadata.md)

평가는 매니페스트에 선언된 Prometheus 룰을 기준으로 합니다. Operator가 Prometheus에서 무시하는 Thanos Ruler 전용 `partial_response_strategy`는 내보낼 때 제외합니다. Operator admission 단계의 변경과 `enforcedNamespaceLabel` 적용은 범위 밖입니다. [Prometheus Operator API 문서](https://prometheus-operator.dev/docs/api-reference/api/)
