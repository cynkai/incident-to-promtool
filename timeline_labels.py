"""Read firing labels and annotations from promtool's empty-expectation alert probes."""

from ast import literal_eval
import re


_INVALID = "could not read firing alert labels from the promtool timeline probe"
_HEADER = re.compile(
    r"(?:    name: (?s:.+),\n)?    alertname: (.+), time: (?:[0-9]+(?:ms|[smhdwy]))+, *"
)
# Prometheus prints label names outside the legacy grammar and all values
# with strconv.Quote. Only pass a single validated quoted string to literal_eval.
_QUOTED = r'"(?:[^"\\\x00-\x1f\x7f]|\\(?:["\\abfnrtv]|x[0-7][0-9a-fA-F]|u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}))*"'
_PAIR = re.compile(rf'([a-zA-Z_][a-zA-Z0-9_]*|{_QUOTED})=({_QUOTED})(, |$)')


def _unquote(token):
    if not token.startswith('"'):
        return token
    if "\\" not in token:
        return token[1:-1]
    try:
        value = literal_eval(token)
        value.encode("utf-8")
    except (SyntaxError, ValueError, UnicodeError):
        raise ValueError(_INVALID) from None
    return value


def _label_set(line, field):
    start = f"              {field}:{{"
    if not line.startswith(start) or not line.endswith("}"):
        raise ValueError(_INVALID)
    body = line[len(start):-1]
    labels = {}
    pos = 0
    while pos < len(body):
        pair = _PAIR.match(body, pos)
        if not pair or (pair[3] and pair.end() == len(body)):
            raise ValueError(_INVALID)
        key = _unquote(pair[1])
        if not key or key in labels:
            raise ValueError(_INVALID)
        labels[key] = _unquote(pair[2])
        pos = pair.end()
    return labels


def _firing_alerts(detail, alertname):
    """Consume to the end to reject malformed instances even after a valid match."""
    header, _, body = detail.rpartition("\n        exp:[], \n        got:[\n")
    match = _HEADER.fullmatch(header)
    if not match or match[1] != alertname:
        raise ValueError(_INVALID)
    lines = body.split("\n")
    if len(lines) < 4 or len(lines) % 3 != 1 or lines.pop() != "            ]":
        raise ValueError(_INVALID)

    for pos in range(0, len(lines), 3):
        index, actual, annotations = lines[pos:pos + 3]
        if index != f"            {pos // 3}:":
            raise ValueError(_INVALID)
        labels = _label_set(actual, "Labels")
        if labels.get("alertname") != alertname:
            raise ValueError(_INVALID)
        if pos + 3 < len(lines):
            if not annotations.endswith(","):
                raise ValueError(_INVALID)
            annotations = annotations[:-1]
        yield labels, _label_set(annotations, "Annotations")


def recorded_alerts(detail, alertname):
    """Preserve promtool's sorted, duplicate-inclusive output for a native exp_alerts list."""
    alerts = []
    for labels, annotations in _firing_alerts(detail, alertname):
        # promtool adds the checkpoint's alertname to every expected label set.
        del labels["alertname"]
        alerts.append({"exp_labels": labels, "exp_annotations": annotations})
    return alerts


def _matching_firing_labels(detail, alertname, match_labels):
    for labels, _ in _firing_alerts(detail, alertname):
        if match_labels is None or match_labels.items() <= labels.items():
            yield labels


def firing_labels_match(detail, alertname, match_labels):
    """Check the full diagnostic without retaining distinct instance identities."""
    matched = False
    for _ in _matching_firing_labels(detail, alertname, match_labels):
        matched = True
    return matched


def firing_identities(detail, alertname, match_labels=None):
    """Return final label sets at one tick, independent of annotations and rule order."""
    matches = _matching_firing_labels(detail, alertname, match_labels)
    return {frozenset(labels.items()) for labels in matches}


def firing_instance_count(detail, alertname, match_labels=None):
    return len(firing_identities(detail, alertname, match_labels))


def varying_label_names(identities):
    """Find keys with different values or missing from some identities, without exposing values."""
    if len(identities) < 2:
        return []
    reference = next(iter(identities))
    return sorted({name for identity in identities for name, _ in identity ^ reference})
