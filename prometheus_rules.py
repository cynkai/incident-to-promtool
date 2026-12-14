"""Read native Prometheus rule names and expressions without changing their scalar spelling."""

from contextlib import closing
from functools import lru_cache
import json
import re

from kubernetes_rules import rules_yaml_loader


LEGACY_LABEL_NAME = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*")
LEGACY_METRIC_NAME = re.compile(r"[a-zA-Z_:][a-zA-Z0-9_:]*")
# These tokens cannot stand in the metric_identifier position of a series.
METRIC_PREFIX_EXCEPTIONS = {"atan2", "bool", "group_left", "group_right", "ignoring", "inf", "nan", "on"}
_QUOTED_CHARACTERS = re.compile(r"[\x7f-\x9f\u2028\u2029\ufffd-\uffff]")


def escape_prometheus_text(text):
    # Go's YAML reader rejects raw control characters and folds some Unicode
    # line breaks. The PromQL lexer also treats a raw U+FFFD as invalid input.
    return _QUOTED_CHARACTERS.sub(lambda m: f"\\u{ord(m[0]):04x}", text)


def promql_string_literal(value):
    return escape_prometheus_text(json.dumps(value, ensure_ascii=False))


def valid_prometheus_name(value):
    if not isinstance(value, str) or not value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def promql_label_name(name):
    if LEGACY_LABEL_NAME.fullmatch(name):
        return name
    return promql_string_literal(name)


def can_use_metric_prefix(name):
    return bool(LEGACY_METRIC_NAME.fullmatch(name)) and name.lower() not in METRIC_PREFIX_EXCEPTIONS


@lru_cache(maxsize=2)
def _native_loader(yaml, review):
    if review:
        from rule_sweep import rule_yaml_types

        loader, _ = rule_yaml_types(yaml)
        return loader
    return rules_yaml_loader(yaml, preserve_scalars=True)


def utf8_text(value, label):
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError(f"{label} cannot be represented as UTF-8") from exc
    return str(value)


def rule_text_mapping(value, location, field):
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"{location}: {field} must be a mapping of scalar keys to scalar values")
    entries = {}
    for key, item in value.items():
        # Prometheus skips null keys and decodes null values in string maps as "".
        if key is None:
            continue
        if not isinstance(key, str):
            raise ValueError(f"{location}: {field} requires scalar keys")
        key = utf8_text(key, f"{location}: {field} key")
        if item is None:
            item = ""
        if not isinstance(item, str):
            raise ValueError(f"{location}: {field}[{key!r}] must be a YAML scalar")
        entries[key] = utf8_text(item, f"{location}: {field}[{key!r}]")
    return entries


def iter_grouped_rules(sources, *, dependency_error, review=False, require_group_names=False, include_group_labels=False):
    """Yield each rule and its group context from a native rule file's first document."""
    try:
        import yaml
    except ImportError as exc:
        raise ValueError(dependency_error) from exc

    loader = _native_loader(yaml, review)
    for source, content in sources:
        try:
            # Prometheus loads the first YAML document from each rule file.
            with closing(yaml.load_all(content, Loader=loader)) as documents:
                document = next(documents, None)
        except (yaml.YAMLError, ValueError, OverflowError, RecursionError) as exc:
            raise ValueError(f"{source}: invalid Prometheus rule YAML: {exc}") from exc
        if document in (None, "", {}):
            continue
        groups = document.get("groups") if isinstance(document, dict) else None
        if review and isinstance(document, dict) and "groups" in document and groups is None:
            continue
        if not isinstance(groups, list):
            raise ValueError(f"{source}: expected a Prometheus rule document with a groups list")
        for group_index, group in enumerate(groups, start=1):
            # promtool skips null entries in both lists. Keep the original positions.
            if review and group is None:
                continue
            group_location = f"{source}, group {group_index}"
            group_name = group.get("name") if isinstance(group, dict) else None
            group_labels = None
            if require_group_names or include_group_labels:
                if not isinstance(group_name, str) or not group_name:
                    raise ValueError(f"{group_location}: rule group must have a nonempty name")
                group_name = utf8_text(group_name, f"{group_location}: group name")
            if include_group_labels:
                group_labels = rule_text_mapping(group.get("labels"), group_location, "labels")
            rules = group.get("rules", []) if isinstance(group, dict) else None
            if review and isinstance(group, dict) and rules is None:
                continue
            if not isinstance(rules, list):
                raise ValueError(f"{group_location}: expected a rule group with a rules list")
            for rule_index, rule in enumerate(rules, start=1):
                if review and rule is None:
                    continue
                rule_location = f"{group_location}, rule {rule_index}"
                kinds = [key for key in ("alert", "record") if isinstance(rule, dict) and key in rule]
                if review:
                    # Prometheus treats an empty or null name as an unset field.
                    kinds = [key for key in kinds if rule[key] not in (None, "")]
                if len(kinds) != 1:
                    raise ValueError(f"{rule_location}: a rule must have exactly one alert or record name")
                kind = kinds[0]
                name = rule[kind]
                if not isinstance(name, str) or not (name if review else name.strip()):
                    raise ValueError(f"{rule_location}: {kind} must have a nonempty name")
                if review:
                    name = utf8_text(name, f"{rule_location}: {kind} name")
                yield group_name, group_labels, kind, str(name), rule_location, rule


def iter_rule_definitions(sources, *, dependency_error, review=False, require_group_names=False):
    """Yield group name, kind, name, location and rule from each file's first document."""
    definitions = iter_grouped_rules(sources, dependency_error=dependency_error, review=review,
                                     require_group_names=require_group_names)
    for group, _, kind, name, location, rule in definitions:
        yield group, kind, name, location, rule


def iter_native_rules(sources, *, dependency_error, review=False):
    """Yield kind, name, location and expression for every rule in the first document of each file."""
    definitions = iter_rule_definitions(sources, dependency_error=dependency_error, review=review)
    for _, kind, name, location, rule in definitions:
        yield kind, name, location, rule.get("expr")
