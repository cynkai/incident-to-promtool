"""Cross-check candidate alert names against the original incident checkpoints."""

from collections import Counter, defaultdict

from prometheus_rules import iter_rule_definitions, utf8_text


ALERT_COVERAGE_MODES = ("referenced", "all", "positive")
_RESULTS = {
    "covered": "Covered",
    "missing_rule": "Missing alert rule",
    "untested": "No checkpoints",
    "no_positive": "No positive checkpoint",
}


def alert_coverage_result(check):
    return _RESULTS[check["status"]]


def check_alert_coverage(fixtures, rules, mode):
    if mode is None:
        return None
    if mode not in ALERT_COVERAGE_MODES:
        raise ValueError("unknown alert coverage mode")

    # Read the exact native bytes staged for promtool, including converted
    # PrometheusRule objects, archived candidates and generated sweep values.
    sources = ((f"candidate rule file {i}", data) for i, data in enumerate(rules, start=1))
    hint = "Alert rule coverage requires PyYAML 6. Install 'incident-to-promtool[review]'."
    definitions = iter_rule_definitions(sources, dependency_error=hint, review=True)
    alerts = Counter(name for _, kind, name, _, _ in definitions if kind == "alert")

    checkpoints = Counter()
    positive = Counter()
    paths = defaultdict(dict)
    for fixture in fixtures:
        path = str(fixture.path)
        for group in fixture.data["tests"]:
            for checkpoint in group["alert_rule_test"]:
                name = utf8_text(checkpoint["alertname"], "checkpoint alertname")
                paths[name][path] = None
                checkpoints[name] += 1
                expected = checkpoint.get("exp_alerts")
                if expected is not None and (not isinstance(expected, list)
                                             or any(not isinstance(alert, dict) for alert in expected)):
                    raise ValueError(f"{path}: exp_alerts must be a list of expected alerts")
                if expected:
                    positive[name] += 1

    names = set(checkpoints)
    if mode != "referenced":
        names.update(alerts)
    checks = []
    for name in sorted(names):
        if not alerts[name]:
            status = "missing_rule"
        elif not checkpoints[name]:
            status = "untested"
        elif mode == "positive" and not positive[name]:
            status = "no_positive"
        else:
            status = "covered"
        checks.append({
            "alertname": name, "rule_count": alerts[name], "checkpoints": checkpoints[name],
            "positive_checkpoints": positive[name], "fixtures": list(paths[name]), "status": status,
        })
    return {"mode": mode, "passed": all(row["status"] == "covered" for row in checks), "checks": checks}
