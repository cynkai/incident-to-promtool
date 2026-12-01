"""Generate alert timing variants of an already native Prometheus ruleset."""

from contextlib import closing
from itertools import pairwise, product

from incident_to_promtool import DURATION_PART, MAX_PROMTOOL_DURATION_MS, UNIT_MS, duration_ms
from kubernetes_rules import rules_yaml_loader


class RuleScalar(str):
    """The original spelling, YAML tag and quoting of a native rule scalar."""


def rule_yaml_types(yaml, *, merge_in_source_order=False):
    loader = rules_yaml_loader(yaml, merge_in_source_order=merge_in_source_order)

    def read_scalar(reader, node):
        spelling = reader.construct_scalar(node)
        if node.tag == "tag:yaml.org,2002:binary":
            text = reader.construct_yaml_binary(node).decode("utf-8", errors="surrogateescape")
        else:
            text = spelling
        value = RuleScalar(text)
        value.spelling = spelling
        value.tag = node.tag
        value.style = node.style
        return value

    # Go decodes fields according to the rule schema. 'on' can be an expression
    # or label string while group.limit must remain numeric when emitted.
    for kind in ("str", "bool", "int", "float", "timestamp", "binary"):
        loader.add_constructor(f"tag:yaml.org,2002:{kind}", read_scalar)

    class RuleDumper(yaml.SafeDumper):
        pass

    def write_scalar(writer, value):
        return writer.represent_scalar(value.tag, value.spelling, style=value.style)

    RuleDumper.add_representer(RuleScalar, write_scalar)
    return loader, RuleDumper


def rule_duration_ms(value, field):
    if value == "0":
        return 0
    milliseconds = duration_ms(value)
    units = [UNIT_MS[unit] for _, unit in DURATION_PART.findall(value)]
    if any(previous <= following for previous, following in pairwise(units)):
        raise ValueError(f"invalid {field} duration {value!r}: units must descend without repetition")
    if milliseconds > MAX_PROMTOOL_DURATION_MS:
        raise ValueError(f"{field} duration {value!r} exceeds the supported Prometheus duration range")
    return milliseconds


def keep_firing_for_ms(value):
    return rule_duration_ms(value, "keep_firing_for")


def checked_durations(durations, field="keep_firing_for"):
    if isinstance(durations, str) or not durations:
        raise ValueError(f"supply one or more {field} duration values")
    seen = {}
    for value in durations:
        milliseconds = rule_duration_ms(value, field)
        if milliseconds in seen:
            raise ValueError(f"duplicate {field} duration {value!r}, equivalent to {seen[milliseconds]!r}")
        seen[milliseconds] = value
    if not seen:
        raise ValueError(f"supply one or more {field} duration values")
    return list(seen.values())


def alert_locations(document, alertname, source):
    if document is None:
        return
    if not isinstance(document, dict) or (document and "groups" not in document):
        raise ValueError(f"{source}: expected a native Prometheus mapping with groups")
    groups = document.get("groups")
    if groups is None:
        return
    if not isinstance(groups, list):
        raise ValueError(f"{source}: groups must be a list")
    for group_index, group in enumerate(groups):
        location = f"{source}, group {group_index + 1}"
        if not isinstance(group, dict):
            raise ValueError(f"{location}: expected a group mapping")
        rules = group.get("rules")
        if rules is None:
            continue
        if not isinstance(rules, list):
            raise ValueError(f"{location}: rules must be a list")
        for rule_index, rule in enumerate(rules):
            if not isinstance(rule, dict):
                raise ValueError(f"{location}, rule {rule_index + 1}: expected a rule mapping")
            if rule.get("alert") is not None and not isinstance(rule["alert"], str):
                raise ValueError(f"{location}, rule {rule_index + 1}: expected a scalar alert name")
            if rule.get("alert") == alertname:
                yield group_index, rule_index


def rule_location(index, document, group_index, rule_index):
    group = document["groups"][group_index]
    name = f" ({group['name']!r})" if isinstance(group.get("name"), str) else ""
    return f"native rule file {index + 1}, group {group_index + 1}{name}, rule {rule_index + 1}"


def prepare_timing_sweep(rule_documents, alertname, pending_values=None, keep_values=None):
    """Validate the inputs now and yield independent rule variants as they are requested."""
    if not isinstance(alertname, str) or not alertname.strip():
        raise ValueError("the sweep requires a nonempty alert name")
    axes = {}
    if pending_values is not None:
        axes["for"] = checked_durations(pending_values, "for")
    if keep_values is not None:
        axes["keep_firing_for"] = checked_durations(keep_values, "keep_firing_for")
    if not axes:
        raise ValueError("supply at least one for or keep_firing_for duration")
    try:
        import yaml
    except ImportError as exc:
        fields = " and ".join(axes)
        raise ValueError(f"{fields} sweeps require PyYAML. Install 'incident-to-promtool[sweep]'.") from exc

    loader, dumper = rule_yaml_types(yaml)
    rule_documents = list(rule_documents)
    selected = None
    for index, contents in enumerate(rule_documents):
        source = f"native rule file {index + 1}"
        try:
            # Prometheus reads the first YAML document from each native rule file.
            with closing(yaml.load_all(contents, Loader=loader)) as documents:
                document = next(documents, None)
        except (yaml.YAMLError, RecursionError) as exc:
            raise ValueError(f"{source}: could not read native Prometheus YAML: {exc}") from exc
        for group_index, rule_index in alert_locations(document, alertname, source):
            location = index, document, group_index, rule_index
            if selected is not None:
                raise ValueError(f"alert {alertname!r} matches more than one rule: "
                                 f"{rule_location(*selected)} and {rule_location(*location)}")
            selected = location
    if selected is None:
        raise ValueError(f"alert {alertname!r} was not found in the native rule files")
    return timing_variants(rule_documents, selected, axes, yaml, dumper)


def timing_variants(rule_documents, selected, axes, yaml, dumper):
    index, document, group_index, rule_index = selected
    group = document["groups"][group_index]
    for values in product(*axes.values()):
        params = dict(zip(axes, values, strict=True))
        # Replace the selected path without mutating mappings shared through YAML aliases or merges.
        rules = list(group["rules"])
        rules[rule_index] = {**rules[rule_index], **params}
        groups = list(document["groups"])
        groups[group_index] = {**group, "rules": rules}
        files = list(rule_documents)
        try:
            files[index] = yaml.dump({**document, "groups": groups}, Dumper=dumper, sort_keys=False,
                                     allow_unicode=True, encoding="utf-8")
        except (yaml.YAMLError, RecursionError) as exc:
            raise ValueError(f"native rule file {index + 1}: could not write rule YAML: {exc}") from exc
        yield params, files


def expand_keep_firing_for(rule_documents, alertname, durations):
    """Return one ordered list of native rule files for each requested hold duration."""
    variants = prepare_timing_sweep(rule_documents, alertname, keep_values=durations if durations is not None else ())
    return {params["keep_firing_for"]: files for params, files in variants}
