# Check pull requests

Run the same checks in CI. The detailed input tables are in Korean.

## Check a rule change in CI

Use `timeline` to compare an alert across Git revisions. The GitHub Action can enforce quiet periods, firing and recovery deadlines, first-firing delay limits, refire limits and [limits on simultaneous and distinct alert instances](alert-rules.md#count-distinct-alert-instances) from a committed policy. [GitHub Action timing policy](ko/ci.md#발화-지연-정책)

When a rule change fails replay, GitHub Checks shows the failed checkpoint, timing limit, [alert rule coverage](alert-rules.md#catch-a-renamed-alert) or sample coverage check. The report includes a replay command pinned to the same Git commits. If CI generated the fixture, set `archive-working-inputs: 'true'` and save `replay.sh` and `working-inputs.zip` together. From a clone with the recorded commits, run `sh /path/to/replay.sh` to reproduce the check with the original samples. [Pull request checks](ko/ci.md) · [Save CI-generated fixtures](ko/ci.md#ci에서-생성한-입력까지-보관하기)

Use `verify-bundle --bundle-dir incidents` to check every committed ZIP under a directory. Add `--changed-since REF` to check bundles added or changed since a baseline commit. For large batches, the GitHub Action shows failures first in the step summary and provides the full report through `report-path`. [Directory verification](ko/bundles.md#git-디렉터리에서-번들-찾기) · [PR workflow](ko/ci.md#pr에서-새-번들-검증)

Hash and sample checks work without `promtool`. To run the archived tests too, add `--replay` to `verify-bundle` or set `replay: 'true'` on the `verify-bundle` Action. Install `promtool` on the runner's `PATH` or specify its location with `--promtool` on the CLI or `promtool-path` in the Action. Replay works with multiple ZIPs, Git revisions, coverage checks, JSON and JUnit reports. A failed check returns **1**. An invalid bundle or execution error returns **2**.

Commit a fixture for your own incident, compare rule changes between Git refs, and add the same check to CI. Detailed examples are available in Korean. [Capture an incident](ko/capture.md) · [Plan capture selectors](ko/capture.md#캡처할-시계열-계획) · [Raw metric snapshot](ko/capture.md#원본-시계열-스냅샷) · [Bundle an incident](ko/bundles.md) · [Inspect sample gaps](ko/capture.md#시계열-표본-간격-확인) · [Alertmanager webhook](ko/capture.md#alertmanager-웹훅으로-기대-동작-만들기) · [Native Prometheus rules](ko/compare.md) · [Git ref comparison](ko/compare.md#git-커밋으로-비교) · [Kubernetes PrometheusRule](ko/kubernetes.md) · [GitHub Action](ko/ci.md)

For Kubernetes manifests, install the `kubernetes` extra with `python3 -m pip install 'incident-to-promtool[kubernetes] @ https://github.com/cynkai/incident-to-promtool/archive/refs/tags/v0.25.0.zip'`.
