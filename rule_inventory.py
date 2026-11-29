"""Inventory native rule definitions for optional current-file comparisons."""

from collections import Counter

from prometheus_rules import iter_rule_definitions, utf8_text


FIELDS = {"alert": ("expr", "for", "keep_firing_for"), "record": ("expr",)}


def scalar_value(value, location, field):
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{location}: {field} must be a YAML scalar or null")
    return utf8_text(value, f"{location}: {field}")


class RuleInventory:
    def __init__(self):
        self.names = Counter()
        self.occurrences = Counter()
        self.values = {}

    def collect(self, source, document, *, names, fields):
        detail = "field" if fields else "name"
        hint = (f"Rule {detail} comparison requires PyYAML 6. Install it with "
                "python3 -m pip install 'incident-to-promtool[review]' or 'PyYAML>=6,<7'.")
        definitions = iter_rule_definitions([(source, document)], dependency_error=hint, review=True,
                                            require_group_names=fields)
        for group, kind, name, location, rule in definitions:
            if names:
                self.names[kind, name] += 1
            if fields:
                key = (group, kind, name)
                values = tuple(scalar_value(rule.get(field), location, field) for field in FIELDS[kind])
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


def field_report(reference, current, side):
    changes, unpaired = [], []
    for key in sorted(reference.occurrences.keys() | current.occurrences.keys()):
        group, kind, name = key
        identity = {"group": group, "kind": kind, "name": name}
        before, now = reference.occurrences[key], current.occurrences[key]
        if before != 1 or now != 1:
            unpaired.append({**identity, "reference_count": before, "current_count": now})
            continue
        for field, old, new in zip(FIELDS[kind], reference.values[key], current.values[key], strict=True):
            if old != new:
                changes.append({**identity, "field": field, "reference_value": old, "current_value": new})
    return {"reference": side, "changes": changes, "unpaired": unpaired}
