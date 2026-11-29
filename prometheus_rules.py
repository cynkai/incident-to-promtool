"""Read native Prometheus rule names and expressions without changing their scalar spelling."""

from contextlib import closing
from functools import lru_cache

from kubernetes_rules import rules_yaml_loader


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


def iter_rule_definitions(sources, *, dependency_error, review=False, require_group_names=False):
    """Yield group, kind, name, location and rule mapping from each file's first document."""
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
            group_location = f"{source}, group {group_index}"
            group_name = group.get("name") if isinstance(group, dict) else None
            if require_group_names:
                if not isinstance(group_name, str) or not group_name:
                    raise ValueError(f"{group_location}: rule group must have a nonempty name")
                group_name = utf8_text(group_name, f"{group_location}: group name")
            rules = group.get("rules", []) if isinstance(group, dict) else None
            if review and isinstance(group, dict) and rules is None:
                continue
            if not isinstance(rules, list):
                raise ValueError(f"{group_location}: expected a rule group with a rules list")
            for rule_index, rule in enumerate(rules, start=1):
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
                yield group_name, kind, str(name), rule_location, rule


def iter_native_rules(sources, *, dependency_error, review=False):
    """Yield kind, name, location and expression for every rule in the first document of each file."""
    for _, kind, name, location, rule in iter_rule_definitions(sources, dependency_error=dependency_error, review=review):
        yield kind, name, location, rule.get("expr")
