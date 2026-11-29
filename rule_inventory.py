"""Inventory native rule definitions for optional current-file comparisons."""

from collections import ChainMap, Counter

from prometheus_rules import iter_grouped_rules, rule_text_mapping, utf8_text


SCALAR_FIELDS = {"alert": ("expr", "for", "keep_firing_for"), "record": ("expr",)}


def scalar_value(value, location, field):
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{location}: {field} must be a YAML scalar or null")
    return utf8_text(value, f"{location}: {field}")


def configured_fields(rule, kind, location, group_labels):
    values = {field: scalar_value(rule.get(field), location, field) for field in SCALAR_FIELDS[kind]}
    labels = rule_text_mapping(rule.get("labels"), location, "labels")
    # All rules in a group share its map. Keep rule overrides local without copying inherited entries.
    values["labels"] = ChainMap(labels, group_labels) if labels and group_labels else labels or group_labels
    if kind == "alert":
        values["annotations"] = rule_text_mapping(rule.get("annotations"), location, "annotations")
    return values


class RuleInventory:
    def __init__(self):
        self.names = Counter()
        self.occurrences = Counter()
        self.values = {}

    def collect(self, source, document, *, names, fields):
        detail = "field" if fields else "name"
        hint = (f"Rule {detail} comparison requires PyYAML 6. Install it with "
                "python3 -m pip install 'incident-to-promtool[review]' or 'PyYAML>=6,<7'.")
        definitions = iter_grouped_rules([(source, document)], dependency_error=hint, review=True, include_group_labels=fields)
        for group, group_labels, kind, name, location, rule in definitions:
            if names:
                self.names[kind, name] += 1
            if fields:
                key = (group, kind, name)
                values = configured_fields(rule, kind, location, group_labels)
                self.occurrences[key] += 1
                if self.occurrences[key] == 1:
                    self.values[key] = values
                else:
                    self.values.pop(key, None)

    def add_file_slot(self, snapshot):
        self.names.update(snapshot.names)
        for key, count in snapshot.occurrences.items():
            self.occurrences[key] += count
            if self.occurrences[key] == 1:
                self.values[key] = snapshot.values[key]
            else:
                self.values.pop(key, None)
        # Further uses of this physical file repeat every key, so the cache only needs its counts.
        snapshot.values.clear()


def name_report(reference, current, side):
    changes = [
        {"kind": kind, "name": name, "reference_count": reference.names[kind, name],
         "current_count": current.names[kind, name]}
        for kind, name in sorted(reference.names.keys() | current.names.keys())
        if reference.names[kind, name] != current.names[kind, name]
    ]
    return {"reference": side, "changes": changes}


def changed_fields(reference, current):
    for field, before in reference.items():
        after = current[field]
        if field in ("labels", "annotations"):
            for key in sorted(before.keys() | after.keys()):
                old, new = before.get(key), after.get(key)
                if old != new:
                    yield {"field": field, "key": key, "reference_value": old, "current_value": new}
        elif before != after:
            yield {"field": field, "reference_value": before, "current_value": after}


def field_report(reference, current, side):
    changes, unpaired = [], []
    for key in sorted(reference.occurrences.keys() | current.occurrences.keys()):
        group, kind, name = key
        identity = {"group": group, "kind": kind, "name": name}
        before, now = reference.occurrences[key], current.occurrences[key]
        if before != 1 or now != 1:
            unpaired.append({**identity, "reference_count": before, "current_count": now})
            continue
        for change in changed_fields(reference.values[key], current.values[key]):
            changes.append({**identity, **change})
    return {"reference": side, "changes": changes, "unpaired": unpaired}
