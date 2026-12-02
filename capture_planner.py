"""Plan direct metric captures from a Prometheus rule dependency graph."""

from collections import defaultdict
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter

from prometheus_rules import (
    can_use_metric_prefix, iter_rule_definitions, promql_label_name, promql_string_literal, utf8_text, valid_prometheus_name,
)


MATCHER_TYPES = {"=", "!=", "=~", "!~"}
GENERATED_METRICS = {"ALERTS", "ALERTS_FOR_STATE"}


@dataclass(frozen=True)
class Rule:
    location: str
    expression: object
    file: str
    group: str | None
    kind: str
    name: str


def _read_rules(sources, *, require_group_names):
    dependency_error = ("Capture planning requires PyYAML 6. Install the planner extra "
                        "with python3 -m pip install 'incident-to-promtool[planner]' "
                        "or install 'PyYAML>=6,<7' for a source checkout.")
    alerts, recordings = defaultdict(list), defaultdict(list)
    for source, contents in sources:
        definitions = iter_rule_definitions([(source, contents)], dependency_error=dependency_error,
                                            require_group_names=require_group_names)
        for group, kind, name, location, rule in definitions:
            index = alerts if kind == "alert" else recordings
            index[name].append(Rule(f"{location} ({kind} {name!r})", rule.get("expr"), source, group, kind, name))
    return alerts, recordings


def _metric_selector(node):
    prefix = node.get("name")
    raw_matchers = node.get("matchers")
    if not isinstance(prefix, str) or not isinstance(raw_matchers, list):
        raise ValueError("malformed PromQL AST selector: expected a metric name and matchers list")

    names = {utf8_text(prefix, "PromQL metric name")} if prefix else set()
    matchers = []
    for matcher in raw_matchers:
        if not isinstance(matcher, dict):
            raise ValueError("malformed PromQL AST selector matcher")
        label, operator, value = matcher.get("name"), matcher.get("type"), matcher.get("value")
        if not isinstance(label, str) or not isinstance(operator, str) or not isinstance(value, str):
            raise ValueError("malformed PromQL AST selector matcher: expected a name, operator and string value")
        if not valid_prometheus_name(label):
            raise ValueError(f"unsupported Prometheus label name {label!r} in selector")
        utf8_text(value, "PromQL selector matcher value")
        if operator not in MATCHER_TYPES:
            raise ValueError(f"unsupported PromQL selector matcher operator {operator!r}")
        if label == "__name__" and operator == "=":
            names.add(value)
        else:
            matchers.append((label, operator, value))

    if not names:
        raise ValueError("dynamic PromQL selector requires a literal metric name or an exact __name__ matcher")
    if len(names) != 1:
        raise ValueError(f"ambiguous PromQL selector has multiple exact metric names: {', '.join(sorted(names))}")
    metric, = names
    if not valid_prometheus_name(metric):
        raise ValueError(f"unsupported Prometheus metric name {metric!r} in selector")
    if metric in GENERATED_METRICS:
        raise ValueError(f"generated metric {metric} cannot be planned as a raw capture")

    # An actual prefixed selector can be rendered without its synthetic __name__
    # matcher. Anonymous exact-name selectors can use names reserved as keywords.
    prefixed = can_use_metric_prefix(prefix) and all(label != "__name__" for label, _, _ in matchers)
    return metric, tuple(sorted(set(matchers))), prefixed


def _expression_selectors(ast):
    pending = [ast]
    while pending:
        node = pending.pop()
        kind = node.get("type") if isinstance(node, dict) else None
        if not isinstance(kind, str):
            raise ValueError("malformed PromQL AST: expected a typed expression node")
        if kind in ("vectorSelector", "matrixSelector"):
            yield _metric_selector(node)
        elif kind in ("numberLiteral", "stringLiteral"):
            if not isinstance(node.get("val"), str):
                raise ValueError(f"malformed PromQL AST {kind}: expected a string value")
        elif kind in ("subquery", "parenExpr", "unaryExpr"):
            pending.append(node.get("expr"))
        elif kind == "aggregation":
            if "param" not in node:
                raise ValueError("malformed PromQL AST aggregation: expected a parameter field")
            if node["param"] is not None:
                pending.append(node["param"])
            pending.append(node.get("expr"))
        elif kind == "binaryExpr":
            pending.extend((node.get("rhs"), node.get("lhs")))
        elif kind == "call":
            function = node.get("func")
            name = function.get("name") if isinstance(function, dict) else None
            arguments = node.get("args")
            if not isinstance(name, str) or not name or not isinstance(arguments, list):
                raise ValueError("malformed PromQL AST call: expected a function name and arguments list")
            if name == "info":
                raise ValueError("info() may read implicit series and is not supported for capture planning")
            pending.extend(reversed(arguments))
        else:
            raise ValueError(f"unsupported PromQL AST node type {kind!r}")


def _format_selector(metric, matchers, prefixed):
    if not prefixed:
        matchers = sorted((*matchers, ("__name__", "=", metric)))
    if not matchers:
        return metric
    body = ",".join(f"{promql_label_name(label)}{op}{promql_string_literal(value)}" for label, op, value in matchers)
    return (metric if prefixed else "") + "{" + body + "}"


def plan_capture(sources: list[tuple[str, bytes]], alertnames, parse_expression, *, show_group_dependencies=False) -> dict:
    """Find raw selectors needed by the selected alerts and their recording rules."""
    alertnames = list(alertnames)
    if any(not isinstance(name, str) or not name.strip() for name in alertnames):
        raise ValueError("alert names must be nonempty strings")
    names = sorted(set(alertnames))
    alerts, recordings = _read_rules(sources, require_group_names=show_group_dependencies)
    missing = [name for name in names if name not in alerts]
    if missing:
        raise ValueError(f"alert rules not found: {', '.join(missing)}")

    selectors = {}
    parsed = {}
    group_edges = set()

    def dependencies(rules):
        recording_names = set()
        for rule in rules:
            expression = rule.expression
            if not isinstance(expression, str) or not expression.strip():
                raise ValueError(f"{rule.location}: requires a nonempty PromQL expr")
            if expression not in parsed:
                try:
                    parsed[expression] = tuple(_expression_selectors(parse_expression(expression)))
                except ValueError as exc:
                    raise ValueError(f"{rule.location}: {exc}") from exc
            for metric, matchers, prefixed in parsed[expression]:
                if metric in recordings:
                    recording_names.add(metric)
                    if show_group_dependencies:
                        for producer in recordings[metric]:
                            if (producer.file, producer.group) != (rule.file, rule.group):
                                group_edges.add((metric, producer.file, producer.group, rule.file, rule.group,
                                                 rule.kind, rule.name))
                else:
                    key = (metric, matchers)
                    selectors[key] = selectors.get(key, False) or prefixed
        return recording_names

    graph = {}
    pending = sorted(dependencies(rule for name in names for rule in alerts[name]), reverse=True)
    while pending:
        metric = pending.pop()
        if metric in graph:
            continue
        graph[metric] = sorted(dependencies(recordings[metric]))
        pending.extend(reversed(graph[metric]))
    try:
        TopologicalSorter(graph).prepare()
    except CycleError as exc:
        raise ValueError(f"recording rule dependency cycle: {' -> '.join(exc.args[1])}") from exc

    report = {
        "schema_version": 1,
        "alertnames": names,
        "recording_rules": sorted(graph),
        "selectors": sorted(_format_selector(metric, matchers, prefixed) for (metric, matchers), prefixed in selectors.items()),
    }
    if show_group_dependencies:
        report["group_dependencies"] = [
            {"metric": metric, "producer": {"file": producer_file, "group": producer_group},
             "consumer": {"file": consumer_file, "group": consumer_group, "kind": kind, "name": name}}
            for metric, producer_file, producer_group, consumer_file, consumer_group, kind, name in sorted(group_edges)
        ]
    return report
