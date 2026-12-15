#!/usr/bin/env python3
"""Create and compare offline promtool rule tests from historical samples."""

import argparse
from bisect import bisect_right
from collections import Counter
from contextlib import ExitStack, contextmanager, nullcontext, suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal, DecimalException, InvalidOperation
import hashlib
from http.client import HTTPException
from itertools import pairwise
import json
import math
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import struct
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory, TemporaryFile
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen
from xml.etree import ElementTree
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile, ZipInfo
import zlib

from alert_coverage import ALERT_COVERAGE_MODES, alert_coverage_result, check_alert_coverage
from prometheus_rules import (
    can_use_metric_prefix, escape_prometheus_text, promql_label_name, promql_string_literal, utf8_text, valid_prometheus_name,
)


ZIP_READ_ERRORS = (BadZipFile, EOFError, RuntimeError, struct.error, zlib.error)
with suppress(ImportError):
    from lzma import LZMAError
    ZIP_READ_ERRORS += (LZMAError,)

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
MILLISECOND = Decimal("0.001")
DURATION_PART = re.compile(r"(\d+)(ms|s|m|h|d|w|y)", re.ASCII)
UNIT_MS = {"ms": 1, "s": 1_000, "m": 60_000, "h": 3_600_000, "d": 86_400_000,
           "w": 7 * 86_400_000, "y": 365 * 86_400_000}
BARE_COVERAGE_METRIC = re.compile(r"(?:[^\W\d]|:)[\w.:]*")
SELECTOR = re.compile(r'(?:[a-zA-Z_:][a-zA-Z0-9_:]*)?(?:\{(?:[^{}"\\]|"(?:[^"\\]|\\.)*")*\})?')
FLOAT = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", re.ASCII)
NONFINITE_TOKENS = ("NaN", "+Inf", "-Inf")
BEARER_TOKEN = re.compile(r"[A-Za-z0-9._~+/-]+=*")
ALERT_MISMATCH = re.compile(r"\A[ \t]*alertname: (.+), time: ([^,\n]+),[ \t]*\n[ \t]*exp:")
MAX_VALUES = 2_000_000
MAX_PROMTOOL_DURATION_MS = (2**63 - 1) // 1_000_000
MAX_TIMELINE_TICKS = 10_000
BUNDLE_FIXTURE = "incident.test.yml"
BUNDLE_CAPTURE_SUMMARY = "capture.json"
BUNDLE_CONFIG = "incident.json"
BUNDLE_MATRIX = "incident.matrix.json"
BUNDLE_RULE_PATH = re.compile(r"rules/rules-[1-9][0-9]*\.yml")
BUNDLE_MANIFEST = "manifest.json"
BUNDLE_MANIFEST_VERSION = 1
BUNDLE_FIXED_FILES = (
    BUNDLE_CONFIG, BUNDLE_MATRIX, BUNDLE_FIXTURE, BUNDLE_CAPTURE_SUMMARY, "coverage.json",
)
SHA256_HEX = re.compile(r"[0-9a-fA-F]{64}")
XML_INVALID = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def duration_ms(value):
    if not isinstance(value, str):
        raise ValueError("durations must be strings such as '30s' or '2m30s'")
    matches = list(DURATION_PART.finditer(value))
    if not matches or "".join(match[0] for match in matches) != value:
        raise ValueError(f"invalid duration: {value!r}")
    return sum(int(match[1]) * UNIT_MS[match[2]] for match in matches)


def as_duration(milliseconds):
    if milliseconds % 1000 == 0:
        return f"{milliseconds // 1000}s"
    return f"{milliseconds}ms"


def timestamp_ms(value):
    if not isinstance(value, str):
        raise ValueError("start and end must be ISO 8601 timestamps with a timezone")
    # fromisoformat can truncate fractional seconds beyond six places,
    # including fractions in the UTC offset. Check before that conversion.
    if any(digits[3:].strip("0") for digits in re.findall(r"[.,](\d+)", value, re.ASCII)):
        raise ValueError("timestamps require a timezone and at most millisecond precision")
    instant = datetime.fromisoformat(value.removesuffix("Z") + "+00:00" if value.endswith("Z") else value)
    if (
        instant.tzinfo is None
        or instant.microsecond % 1000
        or instant.utcoffset().microseconds % 1000
    ):
        raise ValueError("timestamps require a timezone and at most millisecond precision")
    delta = instant - EPOCH
    return instant.astimezone(timezone.utc), (delta.days * 86_400 + delta.seconds) * 1000 + delta.microseconds // 1000


def capture_window(config):
    start, begin_ms = timestamp_ms(config["start"])
    end, end_ms = timestamp_ms(config["end"])
    if end_ms <= begin_ms:
        raise ValueError("end must follow start")
    return (start, begin_ms), (end, end_ms)


def string_map(value, option, check_names=False):
    if not isinstance(value, dict) or any(
        not isinstance(item, str) or (check_names and not valid_prometheus_name(key))
        for key, item in value.items()
    ):
        raise ValueError(f"{option} must be a JSON object with valid names and string values")
    if check_names:
        for key, item in value.items():
            utf8_text(item, f"{option}[{key!r}]")
    return value


def read_json(path):
    with path.open(encoding="utf-8") as source:
        return json.load(source, parse_float=Decimal)


@contextmanager
def staged_output_file(path, mode, **options):
    temporary = NamedTemporaryFile(mode, dir=path.parent, delete=False, **options)
    try:
        yield temporary
    finally:
        temporary.close()
        Path(temporary.name).unlink()


@contextmanager
def new_output_file(path, mode, **options):
    with staged_output_file(path, mode, **options) as temporary:
        with temporary:
            yield temporary
        os.link(temporary.name, path)


def json_document(data):
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def write_new_json(path, data):
    document = json_document(data)
    with new_output_file(path, "wb") as output:
        output.write(document)
    return document


def stream_sha256(source):
    digest = hashlib.sha256()
    for chunk in iter(lambda: source.read(1024 * 1024), b""):
        digest.update(chunk)
    return digest.hexdigest()


def read_rule_sources(paths):
    return [(str(path), path.read_bytes()) for path in paths]


def webhook_test_alerts(item, config_dir):
    from fixture_inputs import reject_constant, unique_object

    source = item["alertmanager_webhook"]
    if not isinstance(source, str) or not source.strip():
        raise ValueError("alertmanager_webhook must name a JSON file")
    path = config_dir / source
    try:
        with path.open(encoding="utf-8") as stream:
            webhook = json.load(stream, parse_float=Decimal, parse_constant=reject_constant,
                                object_pairs_hook=unique_object)
    except (OSError, ValueError, RecursionError) as exc:
        raise ValueError(f"cannot read Alertmanager webhook {path}: {exc}") from exc
    if not isinstance(webhook, dict) or webhook.get("version") != "4":
        raise ValueError(f"{path}: expected an Alertmanager webhook with version '4'")
    truncated = webhook.get("truncatedAlerts", 0)
    if type(truncated) is not int or truncated < 0:
        raise ValueError(f"{path}: truncatedAlerts must be a nonnegative integer")
    if truncated:
        raise ValueError(f"{path}: Alertmanager webhook was truncated ({truncated} alerts omitted)")
    alerts = webhook.get("alerts")
    if not isinstance(alerts, list):
        raise ValueError(f"{path}: Alertmanager webhook requires an alerts array")

    drop_labels = item.get("drop_labels", [])
    if not isinstance(drop_labels, list) or not all(valid_prometheus_name(label) for label in drop_labels):
        raise ValueError("drop_labels must be a list of valid label names")
    excluded = {"alertname", *drop_labels}
    alertname = item["alertname"]
    expected = {}
    for index, alert in enumerate(alerts, start=1):
        location = f"{path}: alert {index}"
        if not isinstance(alert, dict) or alert.get("status") not in ("firing", "resolved"):
            raise ValueError(f"{location} requires a firing or resolved status")
        labels = alert.get("labels")
        if not isinstance(labels, dict):
            raise ValueError(f"{location} requires a labels object")
        if labels.get("alertname") != alertname or alert["status"] != "firing":
            continue
        labels = string_map(
            {label: value for label, value in labels.items() if label not in excluded},
            f"{location} labels", check_names=True,
        )
        annotations = string_map(alert.get("annotations", {}), f"{location} annotations")
        identity = tuple(sorted(labels.items()))
        entry = {"exp_labels": labels, "exp_annotations": annotations}
        if expected.setdefault(identity, entry) != entry:
            raise ValueError(f"{location} has conflicting annotations for the same labels after import")
    if not expected:
        raise ValueError(f"{path}: no firing alerts named {alertname!r}")
    return list(expected.values())


def rule_test_cases(expectations, window, evaluation, config_dir):
    if not isinstance(expectations, list) or not expectations:
        raise ValueError("expectations must contain at least one firing or silent checkpoint")
    tests = []
    checkpoints = set()
    for item in expectations:
        offset = duration_ms(item["at"])
        alertname = item["alertname"]
        if offset > window or offset % evaluation:
            raise ValueError("expectation times must be evaluation ticks within the capture window")
        if not isinstance(alertname, str) or not alertname.strip():
            raise ValueError("an expectation must name the alert rule")
        if (offset, alertname) in checkpoints:
            raise ValueError(f"duplicate expectation for {alertname} at {item['at']}")
        checkpoints.add((offset, alertname))
        if "alertmanager_webhook" in item:
            if "alerts" in item:
                raise ValueError("each expectation must use either alerts or alertmanager_webhook")
            expected = webhook_test_alerts(item, config_dir)
        else:
            if not isinstance(item["alerts"], list):
                raise ValueError("alerts must be a list (use [] for no firing alerts)")
            expected = [
                {
                    "exp_labels": string_map(alert["labels"], "labels", check_names=True),
                    "exp_annotations": string_map(alert.get("annotations", {}), "annotations"),
                }
                for alert in item["alerts"]
            ]
            # Promtool overwrites this label with the checkpoint name before
            # comparison, so a contradictory expectation would silently pass.
            if any(alert["exp_labels"].get("alertname", alertname) != alertname for alert in expected):
                raise ValueError(f"expected alertname label conflicts with checkpoint {alertname!r} at {item['at']}")
        tests.append({"eval_time": as_duration(offset), "alertname": alertname, "exp_alerts": expected})
    return tests


def load_prometheus_bearer_token(path):
    if path is None:
        source = "PROMETHEUS_BEARER_TOKEN"
        token = os.environ.get(source)
        if not token:
            return None
    else:
        source = f"Bearer token file {path}"
        try:
            contents = path.read_bytes()
            line_ending = b"\r\n" if contents.endswith(b"\r\n") else b"\n"
            token = contents.removesuffix(line_ending).decode("ascii")
        except OSError as exc:
            raise ValueError(f"could not read {source}: {exc.strerror}") from None
        except UnicodeError:
            raise ValueError(f"{source} must contain a single nonempty ASCII Bearer token") from None
    if not BEARER_TOKEN.fullmatch(token):
        raise ValueError(f"{source} must contain a single nonempty ASCII Bearer token")
    return token


def redact_bearer_token(detail, token):
    if token is None:
        return detail
    redacted = detail.replace(quote(token, safe=""), "***").replace(token, "***")
    # Omit the detail if another percent-encoded spelling still reveals the token.
    return "***" if token in unquote(redacted) else redacted


class PrometheusSampleLimitError(ValueError):
    """The Prometheus query engine reached its sample limit."""


PROMETHEUS_SAMPLE_LIMIT_MESSAGE = "query processing would load too many samples into memory in query execution"


def prometheus_json(base_url, endpoint, params, *, post=False, bearer_token=None, open_request=urlopen):
    form = urlencode(params)
    url = f"{base_url}/api/v1/{endpoint}"
    request = Request(
        url if post else f"{url}?{form}", data=form.encode("ascii") if post else None,
        headers={"Accept": "application/json"},
    )
    if bearer_token is not None:
        # urllib does not copy unredirected headers to a subsequent request.
        request.add_unredirected_header("Authorization", f"Bearer {bearer_token}")
    try:
        with open_request(request, timeout=30) as response:
            return json.load(response, parse_float=Decimal)
    except HTTPError as exc:
        message = f"Prometheus returned HTTP {exc.code} for /api/v1/{endpoint}"
        error_class = ValueError
        with exc, suppress(ValueError, OSError, HTTPException):
            error = json.loads(exc.read(4096))
            if isinstance(error, dict) and isinstance(error.get("error"), str):
                detail = error["error"]
                if (endpoint == "query" and exc.code == 422 and error.get("status") == "error"
                        and error.get("errorType") == "execution"
                        and detail.partition(": ")[0] == PROMETHEUS_SAMPLE_LIMIT_MESSAGE):
                    error_class = PrometheusSampleLimitError
                message += f": {redact_bearer_token(detail, bearer_token)}"
        raise error_class(message) from None
    except (URLError, HTTPException) as exc:
        reason = exc.reason if isinstance(exc, URLError) else exc
        detail = redact_bearer_token(str(reason), bearer_token)
        raise ValueError(f"Prometheus request failed: {detail}") from None


def prometheus_base_url(value):
    base_url = value.rstrip("/")
    url = urlsplit(base_url)
    if (url.scheme not in ("http", "https") or not url.hostname
            or url.username is not None or url.password is not None or url.query or url.fragment):
        raise ValueError("use an HTTP(S) Prometheus base URL without credentials, query, or fragment")
    return base_url


def https_origin(url):
    port = url.port
    return url.hostname, port if port is not None else 443


class PrometheusTLSRedirectHandler(HTTPRedirectHandler):
    def __init__(self, client_origin=None):
        super().__init__()
        self.client_origin = client_origin

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            target = urlsplit(newurl)
            if target.scheme != "https":
                option = "--client-cert-file" if self.client_origin is not None else "--ca-file"
                raise ValueError(f"Prometheus redirects must stay on HTTPS with {option}")
            if self.client_origin is not None and (
                target.username is not None or target.password is not None or https_origin(target) != self.client_origin
            ):
                raise ValueError("Prometheus redirects must stay on the same HTTPS origin with a client certificate")
        except ValueError:
            fp.close()
            raise
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def reject_encrypted_client_key():
    raise ValueError("Prometheus client key must be unencrypted PEM")


def prometheus_tls_opener(args, base_url):
    url = urlsplit(base_url)
    use_client_certificate = args.client_cert_file is not None
    option = "--client-cert-file" if use_client_certificate else "--ca-file"
    if url.scheme != "https":
        raise ValueError(f"{option} requires an HTTPS Prometheus URL")
    client_origin = https_origin(url) if use_client_certificate else None
    try:
        import ssl
        from urllib.request import HTTPSHandler
    except ImportError:
        raise ValueError(f"{option} requires Python SSL support") from None
    context = ssl.create_default_context()
    if args.ca_file is not None:
        try:
            context.load_verify_locations(cafile=str(args.ca_file))
        except OSError as exc:
            raise ValueError(f"could not load Prometheus CA file {args.ca_file}: {exc.strerror}") from None
    if use_client_certificate:
        try:
            context.load_cert_chain(
                certfile=str(args.client_cert_file),
                keyfile=str(args.client_key_file),
                password=reject_encrypted_client_key,
            )
        except OSError as exc:
            raise ValueError(
                f"could not load Prometheus client certificate {args.client_cert_file} and key "
                f"{args.client_key_file}: {exc.strerror}"
            ) from None
    if ssl.HAS_ALPN:
        context.set_alpn_protocols(["http/1.1"])
    return build_opener(HTTPSHandler(context=context), PrometheusTLSRedirectHandler(client_origin)).open


def prometheus_client(args):
    base_url = prometheus_base_url(args.prometheus_url)
    open_request = urlopen
    if args.ca_file is not None or args.client_cert_file is not None:
        open_request = prometheus_tls_opener(args, base_url)
    bearer_token = load_prometheus_bearer_token(args.bearer_token_file)

    def request_json(endpoint, params, *, post=False):
        return prometheus_json(
            base_url, endpoint, params, post=post, bearer_token=bearer_token, open_request=open_request,
        )

    return request_json


def fetch_matrix(request_json, selector, end, range_width):
    params = {"query": f"{selector}[{as_duration(range_width)}]", "time": end.isoformat()}
    return request_json("query", params)


def fetch_promql_ast(request_json, expression):
    response = request_json("parse_query", {"query": expression}, post=True)
    if not isinstance(response, dict) or response.get("status") != "success" or response.get("warnings"):
        raise ValueError("Prometheus could not parse the expression through /api/v1/parse_query")
    return response.get("data")


def capture_matrix_range(request_json, selector, end, width, *, split_on_limit):
    try:
        matrix = fetch_matrix(request_json, selector, end, width)
    except (ValueError, OSError) as exc:
        prefix = f"Prometheus chunk ending {end.isoformat()}"
        if not split_on_limit or not isinstance(exc, PrometheusSampleLimitError):
            raise ValueError(f"{prefix}: {exc}") from None
        if width == 1:
            raise ValueError(f"{prefix} exceeds the sample limit even at 1ms: {exc}") from None
    else:
        yield matrix
        return

    # Divide (end - width, end] into two adjacent left-open ranges.
    left_width = width // 2
    right_width = width - left_width
    left_end = end - timedelta(milliseconds=right_width)
    yield from capture_matrix_range(request_json, selector, left_end, left_width, split_on_limit=True)
    yield from capture_matrix_range(request_json, selector, end, right_width, split_on_limit=True)


def capture_matrix_chunks(request_json, selectors, end, range_width, chunk_window, *, split_on_limit):
    for selector in selectors:
        for offset in range(0, range_width, chunk_window):
            stop = min(offset + chunk_window, range_width)
            chunk_end = end - timedelta(milliseconds=range_width - stop)
            yield from capture_matrix_range(
                request_json, selector, chunk_end, stop - offset, split_on_limit=split_on_limit,
            )


def capture_matrices(args, config, end, window, *, plan_selectors=None):
    if args.matrix:
        return (read_json(path) for path in args.matrix)
    chunk_window = None
    if args.chunk_window is not None:
        try:
            chunk_window = duration_ms(args.chunk_window)
        except ValueError as exc:
            raise ValueError(f"--chunk-window: {exc}") from None
        if chunk_window <= 0:
            raise ValueError("--chunk-window requires a positive duration")
    # Plan only after local capture validation. Use one authenticated client
    # for the parser requests and the subsequent sample queries.
    request_json = prometheus_client(args) if plan_selectors else None
    selectors = plan_selectors(request_json) if plan_selectors else config["selectors"]
    if not isinstance(selectors, list) or not selectors or any(
        not isinstance(selector, str) or not selector or not SELECTOR.fullmatch(selector)
        for selector in selectors
    ):
        raise ValueError("selectors must contain raw metric selectors, such as requests_total{job=\"api\"}")
    if request_json is None:
        request_json = prometheus_client(args)
    # PromQL ranges are left-open. Start 1ms before the requested capture start.
    range_width = window + 1
    if args.split_on_limit or (chunk_window is not None and chunk_window < range_width):
        return capture_matrix_chunks(
            request_json, selectors, end, range_width, chunk_window or range_width, split_on_limit=args.split_on_limit,
        )
    return (fetch_matrix(request_json, selector, end, range_width) for selector in selectors)


def series_name(labels):
    labels = string_map(labels, "series labels", check_names=True)
    metric = labels.get("__name__", "")
    if not valid_prometheus_name(metric):
        raise ValueError("matrix series must contain a nonempty UTF-8 Prometheus metric name")
    matchers = [
        f"{promql_label_name(key)}={promql_string_literal(value)}"
        for key, value in sorted(labels.items()) if key != "__name__"
    ]
    if not can_use_metric_prefix(metric):
        matchers.insert(0, "__name__=" + promql_string_literal(metric))
        return "{" + ",".join(matchers) + "}"
    return metric + ("{" + ",".join(matchers) + "}" if matchers else "")


@dataclass(frozen=True)
class CapturedSeries:
    labels: dict[str, str]
    samples: dict[int, str]
    nonfinite_counts: Counter = field(default_factory=Counter)


def allow_nonfinite_samples(config):
    setting = config.get("allow_nonfinite_samples", False)
    if type(setting) is not bool:
        raise ValueError("allow_nonfinite_samples must be a JSON boolean")
    return setting


def nonfinite_summary(counts):
    if not counts:
        return {}
    return {"nonfinite_samples": {token: counts[token] for token in NONFINITE_TOKENS}}


def total_nonfinite_samples(samples):
    counts = Counter()
    for series in samples.values():
        counts.update(series.nonfinite_counts)
    return nonfinite_summary(counts)


def format_nonfinite_counts(counts):
    return ", ".join(f"{token} = {counts[token]}" for token in NONFINITE_TOKENS if counts[token])


def sample_timestamp_ms(timestamp):
    # Multiplying a high-precision decimal first can round away a fraction
    # of a millisecond and incorrectly merge distinct samples.
    try:
        seconds = timestamp if isinstance(timestamp, Decimal) else Decimal(str(timestamp))
        if seconds.is_finite() and seconds == seconds.quantize(MILLISECOND):
            return int(seconds * 1000)
    except DecimalException:
        pass
    raise ValueError("sample timestamps must have millisecond precision")


def capture_samples(matrices, start, end, *, allow_empty=False, allow_nonfinite=False):
    """Collect offsets in the window, or absolute milliseconds if both bounds are None."""
    if (start is None) != (end is None):
        raise ValueError("sample bounds must be specified together")
    samples_by_series = {}
    for matrix in matrices:
        if matrix.get("status") != "success" or matrix.get("warnings"):
            raise ValueError("Prometheus capture failed or reported warnings")
        result = matrix["data"]
        if result["resultType"] != "matrix":
            raise ValueError("expected raw matrix data from /api/v1/query with a range selector")
        series_list = result["result"]
        if not isinstance(series_list, (list, tuple)):
            raise ValueError("matrix result must be an array of series")
        for series in series_list:
            labels = series["metric"]
            name = series_name(labels)
            if series.get("histograms"):
                raise ValueError("native histograms require a different fixture format")
            captured = samples_by_series.setdefault(name, CapturedSeries(labels, {}))
            samples = captured.samples
            values = series["values"]
            if not isinstance(values, (list, tuple)):
                raise ValueError("matrix series values must be an array of samples")
            for sample in values:
                if not isinstance(sample, (list, tuple)) or len(sample) != 2:
                    raise ValueError("matrix samples must be timestamp and value pairs")
                timestamp, value = sample
                offset = sample_timestamp_ms(timestamp)
                if start is not None:
                    if not start <= offset <= end:
                        continue
                    offset -= start
                special = value in NONFINITE_TOKENS
                if special:
                    if not allow_nonfinite:
                        raise ValueError(f"found {value} in metric {labels['__name__']!r} at {timestamp}. "
                                         "Set allow_nonfinite_samples to true in the incident config to replay it")
                elif not isinstance(value, str) or not FLOAT.fullmatch(value) or not math.isfinite(float(value)):
                    raise ValueError("expected a finite float sample or a Prometheus NaN, +Inf or -Inf string")
                if offset in samples:
                    if float(samples[offset]).hex() != float(value).hex():
                        raise ValueError(f"conflicting values for {name} at the same timestamp")
                    continue
                samples[offset] = value
                if special:
                    captured.nonfinite_counts[value] += 1

    active = {name: series for name, series in samples_by_series.items() if series.samples}
    if not active and not allow_empty:
        raise ValueError("no float samples found in the capture window")
    return active


def load_capture_samples(args, config, end, begin_ms, end_ms, *, allow_empty):
    allow_nonfinite = allow_nonfinite_samples(config)
    matrices = capture_matrices(args, config, end, end_ms - begin_ms)
    return capture_samples(matrices, begin_ms, end_ms, allow_empty=allow_empty, allow_nonfinite=allow_nonfinite)


def infer_sample_interval(samples_by_series, evaluation):
    step = evaluation
    for series in samples_by_series.values():
        for offset in series.samples:
            step = math.gcd(step, offset)
            if step == 1:
                return step
    return step


def ceil_div(numerator, denominator):
    return (numerator + denominator - 1) // denominator


def slots_fit_shift(offsets, step, max_shift):
    previous_slot = -1
    for offset in offsets:
        slot = ceil_div(offset, step)
        if slot == previous_slot or slot * step - offset > max_shift:
            return False
        previous_slot = slot
    return True


def bounded_sample_interval(samples_by_series, evaluation, window, exact_step, max_shift):
    remaining_slots = MAX_VALUES - len(samples_by_series)
    if remaining_slots <= 0 or sum(len(series.samples) for series in samples_by_series.values()) > MAX_VALUES:
        return None
    offsets_by_series = [sorted(series.samples) for series in samples_by_series.values()]
    last_offsets = [offsets[-1] for offsets in offsets_by_series]
    # The sum of rounded end slots cannot be smaller than sum(offsets) / step.
    smallest = max(exact_step + 1, ceil_div(sum(last_offsets), remaining_slots))
    if smallest > window:
        return None

    candidates = []
    for divisor in range(1, min(window, math.isqrt(evaluation)) + 1):
        complement, remainder = divmod(evaluation, divisor)
        if remainder == 0:
            if smallest <= divisor <= window:
                candidates.append(divisor)
            if complement != divisor and smallest <= complement <= window:
                candidates.append(complement)

    latest = max(last_offsets)
    for step in sorted(candidates):
        if ceil_div(latest, step) * step > window:
            continue
        if sum(ceil_div(last, step) for last in last_offsets) > remaining_slots:
            continue
        if all(slots_fit_shift(offsets, step, max_shift) for offsets in offsets_by_series):
            return step
    return None


@dataclass(frozen=True)
class EncodedSamples:
    series: list[dict[str, str]]
    sample_count: int
    shifted_sample_count: int
    max_shift_ms: int
    expanded_slots: int


def encode_samples(samples_by_series, step, round_up):
    records = []
    sample_count = 0
    shifted_sample_count = 0
    largest_shift = 0
    expanded_slots = 0
    for name, series in sorted(samples_by_series.items()):
        values = []
        next_slot = 0
        for offset, value in sorted(series.samples.items()):
            slot = ceil_div(offset, step)
            delay = slot * step - offset
            if delay:
                if not round_up:
                    raise ValueError(
                        f"a sample is off the {as_duration(step)} grid; "
                        'set sample_interval to "auto", choose a finer interval, or rerun with --round-up'
                    )
                largest_shift = max(largest_shift, delay)
                shifted_sample_count += 1
            missing = slot - next_slot
            if missing < 0:
                raise ValueError("multiple samples land in one fixture slot; choose a finer sample_interval")
            if missing:
                values.append("_" if missing == 1 else f"_x{missing}")
            values.append(value)
            next_slot = slot + 1
        sample_count += len(series.samples)
        expanded_slots += next_slot
        if expanded_slots > MAX_VALUES:
            raise ValueError(f"capture exceeds {MAX_VALUES:,} fixture slots; narrow the window or selectors")
        records.append({"series": name, "values": " ".join(values)})
    return EncodedSamples(records, sample_count, shifted_sample_count, largest_shift, expanded_slots)


def collect_series(matrices, start, end, step, round_up):
    capture = encode_samples(capture_samples(matrices, start, end), step, round_up)
    return capture.series, capture.max_shift_ms


def encode_automatic_samples(samples, evaluation, window, max_shift):
    exact_step = infer_sample_interval(samples, evaluation)
    step = exact_step
    exact_slots = sum(max(series.samples) // exact_step + 1 for series in samples.values())
    if exact_slots > MAX_VALUES:
        if not max_shift:
            raise ValueError(
                f"automatic {as_duration(exact_step)} sample interval exceeds {MAX_VALUES:,} fixture slots; "
                "use a shorter capture window, narrow the selectors, or allow bounded rounding with --max-shift"
            )
        step = bounded_sample_interval(samples, evaluation, window, exact_step, max_shift)
        if step is None:
            raise ValueError(
                f"no automatic interval fits {MAX_VALUES:,} fixture slots with --max-shift {as_duration(max_shift)} "
                "while keeping distinct samples within the capture window; use a shorter window or narrower selectors"
            )
    return encode_samples(samples, step, round_up=step != exact_step), step


def unix_seconds(milliseconds):
    # Write a JSON number directly from integer milliseconds.
    seconds, fraction = divmod(abs(milliseconds), 1000)
    sign = "-" if milliseconds < 0 else ""
    return f"{sign}{seconds}.{fraction:03d}"


def write_matrix_snapshot(path, samples, start_ms):
    with new_output_file(path, "w", encoding="utf-8", newline="\n") as output:
        output.write('{"status":"success","data":{"resultType":"matrix","result":[\n')
        for series_index, (_, series) in enumerate(sorted(samples.items())):
            if series_index:
                output.write(",\n")
            labels = json.dumps(series.labels, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            output.write(f'{{"metric":{labels},"values":[')
            for sample_index, (offset, value) in enumerate(sorted(series.samples.items())):
                if sample_index:
                    output.write(",")
                timestamp = unix_seconds(start_ms + offset)
                output.write(f"[{timestamp},{json.dumps(value)}]")
            output.write("]}")
        output.write("\n]}}\n")


@dataclass(frozen=True)
class PreparedCapture:
    fixture: dict
    summary: dict
    samples: dict[str, CapturedSeries]
    start: datetime
    end: datetime
    begin_ms: int
    coverage: dict | None


def capture_rule_paths(args, config):
    if args.rule_file:
        paths = args.rule_file
    else:
        rule_files = config["rule_files"]
        if not isinstance(rule_files, list) or not rule_files or not all(isinstance(path, str) for path in rule_files):
            raise ValueError("rule_files must contain paths relative to the config file")
        paths = [args.config.parent / path for path in rule_files]
    if any(not path.is_file() for path in paths):
        raise ValueError("every rule file must exist")
    return paths


def rule_template_context(config):
    context = {}
    if "external_labels" in config:
        context["external_labels"] = string_map(config["external_labels"], "external_labels", check_names=True)
    if "external_url" in config:
        if not isinstance(config["external_url"], str):
            raise ValueError("external_url must be a string")
        context["external_url"] = utf8_text(config["external_url"], "external_url")
    return context


def group_eval_order_field(config):
    if "group_eval_order" not in config:
        return {}
    names = config["group_eval_order"]
    if not isinstance(names, list) or any(not valid_prometheus_name(name) or not name.strip() for name in names):
        raise ValueError("group_eval_order must be an array of nonblank UTF-8 group names")
    if len(set(names)) != len(names):
        raise ValueError("group_eval_order must contain unique group names")
    return {"group_eval_order": names}


def prepare_capture(args, config, rule_files, *, recording=False, sample_loader=load_capture_samples):
    policy = parse_coverage_policy(args.max_gap, args.required_metrics)
    start, begin_ms = timestamp_ms(config["start"])
    end, end_ms = timestamp_ms(config["end"])
    window = end_ms - begin_ms
    evaluation = duration_ms(config["evaluation_interval"])
    automatic = config["sample_interval"] == "auto"
    step = evaluation if automatic else duration_ms(config["sample_interval"])
    if window <= 0 or step <= 0 or evaluation <= 0 or evaluation % step:
        raise ValueError("end must follow start and evaluation_interval must be a positive multiple of sample_interval")
    if evaluation > MAX_PROMTOOL_DURATION_MS:
        raise ValueError("evaluation_interval exceeds promtool's supported duration")
    if args.max_shift is not None and not automatic:
        raise ValueError('--max-shift requires sample_interval to be "auto"')
    max_shift = duration_ms(args.max_shift) if args.max_shift is not None else 0
    if args.round_up and not automatic and window % step:
        raise ValueError("with --round-up, end must fall on the sample grid")

    order = group_eval_order_field(config)
    context = rule_template_context(config)
    if recording and config.get("expectations", []) == []:
        tests = []
    else:
        tests = rule_test_cases(config["expectations"], window, evaluation, args.config.parent)
    samples = sample_loader(args, config, end, begin_ms, end_ms, allow_empty=policy is not None)
    coverage = check_capture_coverage(samples, start, end, policy)
    if automatic:
        capture, step = encode_automatic_samples(samples, evaluation, window, max_shift)
        sampling_mode = "auto_bounded" if capture.shifted_sample_count else "auto_exact"
        shift_limit = max_shift if args.max_shift is not None else None
    else:
        capture = encode_samples(samples, step, args.round_up)
        sampling_mode = "fixed_round_up" if args.round_up else "fixed_exact"
        shift_limit = step - 1 if args.round_up else None
    fixture = {
        "rule_files": rule_files,
        "evaluation_interval": as_duration(evaluation),
        **order,
        "tests": [{
            "start_timestamp": start.isoformat(),
            "interval": as_duration(step),
            "input_series": capture.series,
            "alert_rule_test": tests,
            **context,
        }],
    }
    summary = {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "evaluation_interval_ms": evaluation,
        "sample_interval_ms": step,
        "sampling_mode": sampling_mode,
        "max_shift_ms": capture.max_shift_ms,
        "max_shift_limit_ms": shift_limit,
        "series_count": len(capture.series),
        "sample_count": capture.sample_count,
        **total_nonfinite_samples(samples),
        "shifted_sample_count": capture.shifted_sample_count,
        "checkpoint_count": len(tests),
        "expanded_slots": capture.expanded_slots,
    }
    if coverage is not None:
        if coverage["gate"] is not None:
            summary["coverage_gate"] = coverage["gate"]
        if "required_metrics" in coverage:
            summary["required_metrics"] = coverage["required_metrics"]
    return PreparedCapture(fixture, summary, samples, start, end, begin_ms, coverage)


def write_capture_fixture(path, prepared, *, relative=False, verify=None):
    # JSON syntax is also valid YAML, which lets promtool read it without a Python YAML dependency.
    document = (escape_prometheus_text(json.dumps(prepared.fixture, ensure_ascii=False, indent=2)) + "\n").encode("utf-8")
    with new_output_file(path, "wb") as output:
        output.write(document)
        if verify is not None:
            output.flush()
            verify(Path(output.name))
    return {
        "schema_version": 1,
        "fixture_path": path.name if relative else str(path),
        "fixture_sha256": hashlib.sha256(document).hexdigest(),
        **prepared.summary,
    }


def generate(args):
    config = read_json(args.config)
    parent = args.output.parent.resolve()
    rule_files = [Path(os.path.relpath(path.resolve(), parent)).as_posix() for path in capture_rule_paths(args, config)]
    prepared = prepare_capture(args, config, rule_files)
    return write_capture_fixture(args.output, prepared)


def offline_incident_config(prepared, config):
    fixture = prepared.fixture
    return {
        "start": prepared.start.isoformat(),
        "end": prepared.end.isoformat(),
        "sample_interval": config["sample_interval"],
        **({"allow_nonfinite_samples": config["allow_nonfinite_samples"]} if "allow_nonfinite_samples" in config else {}),
        "evaluation_interval": fixture["evaluation_interval"],
        "rule_files": fixture["rule_files"],
        **group_eval_order_field(fixture),
        **rule_template_context(fixture["tests"][0]),
        "expectations": [
            {
                "at": case["eval_time"],
                "alertname": case["alertname"],
                "alerts": [
                    {"labels": alert["exp_labels"], "annotations": alert["exp_annotations"]}
                    for alert in case["exp_alerts"]
                ],
            }
            for case in fixture["tests"][0]["alert_rule_test"]
        ],
    }


def bundled_rule_paths(count):
    return [f"rules/rules-{number}.yml" for number in range(1, count + 1)]


def write_bundle(args):
    if args.output.exists() or args.output.is_symlink():
        raise FileExistsError(args.output)
    config = read_json(args.config)
    rule_paths = list(dict.fromkeys(path.resolve() for path in capture_rule_paths(args, config)))
    rules = [path.read_bytes() for path in rule_paths]
    prepared = prepare_capture(args, config, bundled_rule_paths(len(rules)))
    return write_prepared_bundle(args, args.output, config, prepared, rules)


def write_prepared_bundle(args, destination, config, prepared, rules, *, verify=None):
    """Package the original samples and the exact rules used to prepare the fixture."""
    rule_files = prepared.fixture["rule_files"]
    if rule_files != bundled_rule_paths(len(rules)):
        raise ValueError("expected portable bundle rule paths")
    with TemporaryDirectory(prefix="incident-to-promtool-") as temporary:
        directory = Path(temporary)
        (directory / "rules").mkdir()
        for contents, portable in zip(rules, rule_files):
            (directory / portable).write_bytes(contents)

        summary = write_capture_fixture(directory / BUNDLE_FIXTURE, prepared, relative=True, verify=verify)
        generation_options = ["--round-up"] if args.round_up else []
        if args.max_shift is not None:
            generation_options.extend(("--max-shift", args.max_shift))
        if args.max_gap is not None:
            generation_options.extend(("--max-gap", args.max_gap))
        if "required_metrics" in summary:
            for name in summary["required_metrics"]["names"]:
                argument = name if BARE_COVERAGE_METRIC.fullmatch(name) else json.dumps(name, ensure_ascii=False)
                generation_options.extend(("--require-metric", argument))
        summary["generation_options"] = generation_options
        summary["bundle_manifest_version"] = BUNDLE_MANIFEST_VERSION
        write_new_json(directory / BUNDLE_CAPTURE_SUMMARY, summary)
        write_new_json(directory / BUNDLE_CONFIG, offline_incident_config(prepared, config))
        write_matrix_snapshot(directory / BUNDLE_MATRIX, prepared.samples, prepared.begin_ms)
        coverage = prepared.coverage
        if coverage is None:
            coverage = build_coverage_report(prepared.samples, prepared.start, prepared.end, None)
        write_new_json(directory / "coverage.json", coverage)

        with new_output_file(destination, "w+b") as output:
            with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
                digests = {}
                for name in (*BUNDLE_FIXED_FILES, *rule_files):
                    digest = hashlib.sha256()
                    path = directory / name
                    info = bundle_zip_info(name)
                    info.file_size = path.stat().st_size
                    with path.open("rb") as source, archive.open(info, "w") as member:
                        for chunk in iter(lambda: source.read(1024 * 1024), b""):
                            member.write(chunk)
                            digest.update(chunk)
                    digests[name] = digest.hexdigest()
                manifest = {"schema_version": BUNDLE_MANIFEST_VERSION, "files": digests}
                archive.writestr(bundle_zip_info(BUNDLE_MANIFEST), json_document(manifest))
    return summary


def bundle_zip_info(name):
    # ZipInfo's fixed epoch and explicit mode keep host time and permissions
    # out of the archive, including the manifest entry.
    info = ZipInfo(name)
    info.create_system = 3
    info.external_attr = (stat.S_IFREG | 0o600) << 16
    info.compress_type = ZIP_DEFLATED
    return info


def git_command(repo, *args):
    return ["git", "--no-replace-objects", "--literal-pathspecs", "-C", str(repo), *args]


def git_output(repo, *args, stdout=subprocess.PIPE):
    result = subprocess.run(
        git_command(repo, *args), stdout=stdout, stderr=subprocess.PIPE, check=False,
    )
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(detail or f"git {args[0]} exited with {result.returncode}")
    return result.stdout


def try_copy_batch_blob(process, object_id, destination):
    oid = object_id.encode("ascii")
    process.stdin.write(oid + b"\n")
    process.stdin.flush()
    header = process.stdout.readline(256)
    if header == oid + b" missing\n":
        # No body follows. Keep this reader for the next archive.
        return False
    prefix = oid + b" blob "
    size = header[len(prefix):-1]
    if not header.startswith(prefix) or not header.endswith(b"\n") or not size.isdigit():
        raise ValueError("invalid Git batch blob header")
    remaining = int(size)
    while remaining:
        chunk = process.stdout.read(min(remaining, 1024 * 1024))
        if not chunk:
            raise ValueError("incomplete Git batch blob")
        destination.write(chunk)
        remaining -= len(chunk)
    if process.stdout.read(1) != b"\n":
        raise ValueError("invalid Git batch blob terminator")
    return True


@contextmanager
def git_blob_batch(repo):
    """Copy pinned blobs into seekable destinations with one Git process."""
    process = None
    use_batch = True

    def close_process(abort):
        nonlocal process
        if process is not None:
            with suppress(BrokenPipeError), process:
                if abort:
                    process.kill()
            process = None

    def copy_blob(object_id, destination):
        nonlocal process, use_batch
        if use_batch:
            try:
                if process is None:
                    process = subprocess.Popen(
                        git_command(repo, "cat-file", "--batch"), stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    )
                if try_copy_batch_blob(process, object_id, destination):
                    return
            except (ValueError, OSError):
                # A partial frame cannot be reused. Retry this object with Git's own diagnostic.
                close_process(abort=True)
                use_batch = False
                destination.seek(0)
                destination.truncate()
        git_output(repo, "cat-file", "blob", object_id, stdout=destination)

    try:
        yield copy_blob
    except BaseException:
        close_process(abort=True)
        raise
    else:
        close_process(abort=False)


def resolve_commit(repo, ref):
    try:
        return git_output(repo, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").decode("ascii").strip()
    except ValueError as exc:
        raise ValueError(f"cannot resolve Git ref {ref!r}: {exc}") from exc


def validate_committed_path(path, label):
    if "\\" in path or PureWindowsPath(path).drive or any(part in ("", ".", "..") for part in path.split("/")):
        raise ValueError(f"{label} path {path!r} must be relative to the repository root and use '/' separators")


def committed_entry_metadata(repo, revision, path):
    entries = git_output(repo, "ls-tree", "--full-tree", "-z", revision, "--", path)
    metadata, _, name = entries.removesuffix(b"\0").partition(b"\t")
    return metadata if name == os.fsencode(path) else None


def regular_file_id(metadata, revision, path, label):
    if metadata is None:
        raise ValueError(f"{label} path {path!r} was not found at Git commit {revision}")
    mode, kind, object_id = metadata.decode("ascii").split()
    if kind != "blob" or mode not in ("100644", "100755"):
        raise ValueError(f"{label} path {path!r} is not a regular file at Git commit {revision}")
    return object_id


def committed_file_id(repo, revision, path, label):
    validate_committed_path(path, label)
    return regular_file_id(committed_entry_metadata(repo, revision, path), revision, path, label)


def bundle_path_batches(paths):
    # Mixing a directory and its descendant makes ls-tree recurse through siblings.
    by_depth = {}
    for path in paths:
        try:
            validate_committed_path(path, "bundle")
        except ValueError:
            continue
        by_depth.setdefault(path.count("/"), []).append(path)

    for level in by_depth.values():
        batch, size = [], 0
        for path in level:
            cost = len(os.fsencode(path)) + 3  # Allow for argument separators and quoting.
            if batch and size + cost > 16 * 1024:
                yield batch
                batch, size = [], 0
            batch.append(path)
            size += cost
        yield batch


def committed_bundle_entries(repo, commit, paths):
    entries = {}
    for batch in bundle_path_batches(paths):
        try:
            listing = git_output(repo, "ls-tree", "--full-tree", "-z", commit, "--", *batch)
        except (OSError, ValueError):
            # Retry paths individually if the shared lookup failed.
            continue
        found = {}
        for row in listing.split(b"\0"):
            metadata, _, name = row.partition(b"\t")
            found[name] = metadata
        entries.update((path, found.get(os.fsencode(path))) for path in batch)
    return entries


def committed_blob_inventory(repo, commit, directory, suffix):
    scope = [] if directory == "." else [directory + "/"]
    listing = git_output(repo, "ls-tree", "-r", "--full-tree", "-z", commit, "--", *scope)
    inventory = {}
    for entry in listing.split(b"\0"):
        metadata, _, name = entry.partition(b"\t")
        if name.lower().endswith(suffix) and metadata.split()[1] == b"blob":
            inventory[name] = metadata
    return inventory


def discover_verification_bundles(repo, commit, directory, base_commit, policy_path):
    directory = directory.removesuffix("/")
    if directory != ".":
        validate_committed_path(directory, "bundle directory")
    current = committed_blob_inventory(repo, commit, directory, b".zip")
    if not current:
        if directory != ".":
            entry = committed_entry_metadata(repo, commit, directory)
            if entry is None or entry.split()[1] != b"tree":
                raise ValueError(f"bundle directory {directory!r} is not a directory at Git commit {commit}")
        raise ValueError(f"bundle directory {directory!r} contains no ZIP files at Git commit {commit}")

    selection = {"directory": directory, "available": len(current)}
    previous = {}
    if base_commit is not None:
        selection["base_commit"] = base_commit
        if policy_path is not None:
            policy = policy_path.as_posix()
            validate_committed_path(policy, "bundle coverage policy")
            selection["policy_changed"] = base_commit != commit and (
                committed_entry_metadata(repo, base_commit, policy) != committed_entry_metadata(repo, commit, policy)
            )
        if not selection.get("policy_changed"):
            previous = current if base_commit == commit else committed_blob_inventory(repo, base_commit, directory, b".zip")

    paths, selected = [], {}
    for name in sorted(current):
        try:
            path = name.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(f"bundle path {name!r} at Git commit {commit} must use UTF-8") from exc
        paths.append(path)
        if current[name] != previous.get(name):
            selected[path] = current[name]
    return paths, selected, selection


def read_committed_file(repo, revision, path, label):
    return git_output(repo, "cat-file", "blob", committed_file_id(repo, revision, path, label))


def read_committed_rules(repo, revision, paths):
    return [(f"{revision}:{path}", read_committed_file(repo, revision, path, "rule")) for path in paths]


@dataclass(frozen=True)
class ReplayFixture:
    path: Path | str
    data: dict
    checkpoint_keys: list[set[tuple[str, int]]]
    sha256: str | None
    capture_summary: Path | str | None

    @property
    def checkpoints(self):
        return sum(map(len, self.checkpoint_keys))


def load_replay_fixture(path, contents, checksum, capture_summary):
    try:
        data = json.loads(contents.decode("utf-8"), parse_float=Decimal, object_pairs_hook=unique_json_object)
    except (ValueError, DecimalException, RecursionError) as exc:
        raise ValueError(f"{path}: expected a JSON-formatted fixture generated by this CLI") from exc
    groups = data.get("tests") if isinstance(data, dict) else None
    if not isinstance(groups, list) or not groups or any(
        not isinstance(group, dict)
        or not isinstance(group.get("alert_rule_test"), list)
        or not group["alert_rule_test"]
        or group.get("promql_expr_test")
        for group in groups
    ):
        raise ValueError(f"{path}: expected a generated fixture with alert checkpoints in every test group")
    checkpoint_keys = []
    for number, group in enumerate(groups, start=1):
        identities = set()
        for checkpoint in group["alert_rule_test"]:
            name = checkpoint.get("alertname") if isinstance(checkpoint, dict) else None
            if not isinstance(name, str) or not name.strip():
                raise ValueError(f"{path}: alert checkpoint in group {number} requires an alertname")
            try:
                offset = duration_ms(checkpoint.get("eval_time", "0s"))
            except ValueError as exc:
                raise ValueError(f"{path}: alert {name!r} in group {number}: {exc}") from exc
            if (name, offset) in identities:
                raise ValueError(f"{path}: duplicate checkpoint for {name!r} in group {number} at {as_duration(offset)}")
            identities.add((name, offset))
        checkpoint_keys.append(identities)
    return ReplayFixture(path, data, checkpoint_keys, checksum, capture_summary)


def read_replay_source(
    path, repo, commit, label, *, checksum=False, inventory=None, collect_unreadable=False, read_archive=None,
):
    role = label.replace(" ", "_")
    if read_archive is not None:
        contents = read_archive(role, path)
    elif collect_unreadable:
        from fixture_inputs import open_regular_input

        try:
            with open_regular_input(path) as source:
                contents = source.read()
        except OSError as exc:
            inventory.unreadable(role, path, exc)
            return None, None
    elif commit is not None:
        contents = read_committed_file(repo, commit, path.as_posix(), label)
    else:
        contents = path.read_bytes()
    digest = hashlib.sha256(contents).hexdigest() if checksum or inventory is not None else None
    if inventory is not None:
        inventory.add(role, path, digest)
    return contents, digest


def load_capture_summary(path, contents):
    try:
        summary = json.loads(contents.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError(f"{path}: capture summary must contain valid JSON") from exc
    version = summary.get("schema_version") if isinstance(summary, dict) else None
    if type(version) is not int or version != 1:
        raise ValueError(f"{path}: capture summary requires schema_version 1")
    digest = summary.get("fixture_sha256")
    if not isinstance(digest, str) or not SHA256_HEX.fullmatch(digest):
        raise ValueError(f"{path}: capture summary requires a valid fixture_sha256 (64 hex digits)")
    return summary


def verify_capture_summary(path, checksum, summary, summary_bytes):
    data = load_capture_summary(summary, summary_bytes)
    if data["fixture_sha256"].lower() != checksum:
        raise ValueError(f"{path}: fixture SHA-256 does not match capture summary {summary}")
    return data


def load_replay_fixtures(
    paths, summaries, repo, commit, *, inventory=None, collect_unreadable=False, validation_errors=None, read_archive=None,
):
    if commit is not None or read_archive is not None:
        identities = {path.as_posix() for path in paths}
    else:
        identities = {os.path.realpath(path, strict=not collect_unreadable) for path in paths}
    if len(identities) != len(paths):
        error = ValueError("each incident fixture must be supplied only once")
        if not collect_unreadable:
            raise error
        validation_errors.append(error)
    fixtures = []
    for path, summary in zip(paths, summaries or [None] * len(paths)):
        include_checksum = commit is not None or summary is not None
        contents, checksum = read_replay_source(
            path, repo, commit, "fixture", checksum=include_checksum,
            inventory=inventory, collect_unreadable=collect_unreadable, read_archive=read_archive,
        )
        if summary is not None:
            summary_bytes, _ = read_replay_source(
                summary, repo, commit, "capture summary", inventory=inventory,
                collect_unreadable=collect_unreadable, read_archive=read_archive,
            )
            if summary_bytes is None:
                continue
        if validation_errors or contents is None:
            continue
        try:
            if summary is not None:
                verify_capture_summary(path, checksum, summary, summary_bytes)
            fixtures.append(load_replay_fixture(path, contents, checksum if include_checksum else None, summary))
        except ValueError as exc:
            if validation_errors is None:
                raise
            # Finish hashing all inputs so drift is reported even when a changed fixture no longer validates.
            validation_errors.append(exc)
    return fixtures


@contextmanager
def batch_bundle_source(repo, commit, paths, entries=None):
    if commit is None or not paths or (len(paths) == 1 and entries is None):
        yield None
        return
    if entries is None:
        entries = committed_bundle_entries(repo, commit, paths)
    with git_blob_batch(repo) as copy_blob:
        def copy_bundle(path, destination):
            if path in entries:
                validate_committed_path(path, "bundle")
                object_id = regular_file_id(entries[path], commit, path, "bundle")
            else:
                object_id = committed_file_id(repo, commit, path, "bundle")
            copy_blob(object_id, destination)

        yield copy_bundle


@contextmanager
def open_bundle_archive(path, *, repo=None, commit=None, copy_bundle=None):
    with ExitStack() as stack:
        source = path
        if commit is not None:
            source = stack.enter_context(TemporaryFile())
            if copy_bundle is None:
                object_id = committed_file_id(repo, commit, path, "bundle")
                git_output(repo, "cat-file", "blob", object_id, stdout=source)
            else:
                copy_bundle(path, source)
            source.seek(0)
        try:
            archive = stack.enter_context(ZipFile(source))
            names = set(archive.namelist())
            if len(names) != len(archive.infolist()):
                raise ValueError(f"{path}: ZIP archive contains duplicate member names")
            yield archive, names
        except ZIP_READ_ERRORS as exc:
            raise ValueError(f"{path}: could not read the incident bundle ZIP: {exc}") from exc


def bundle_member_info(archive, path, name):
    try:
        entry = archive.getinfo(name)
    except KeyError as exc:
        raise ValueError(f"{path}: missing ZIP member {name!r}") from exc
    kind = stat.S_IFMT(entry.external_attr >> 16) if entry.create_system == 3 else 0
    if entry.orig_filename != name or entry.is_dir() or entry.external_attr & 0x10 or kind not in (0, stat.S_IFREG):
        raise ValueError(f"{path}: ZIP member {name!r} must be a regular file")
    return entry


def verify_bundle_member_hash(path, name, checksum, manifest):
    if checksum != manifest[name]:
        raise ValueError(f"{path}!{name}: SHA-256 does not match {BUNDLE_MANIFEST}")


def read_bundle_member(archive, path, name, manifest=None):
    contents = archive.read(bundle_member_info(archive, path, name))
    if manifest is not None:
        verify_bundle_member_hash(path, name, hashlib.sha256(contents).hexdigest(), manifest)
    return contents


def unique_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def read_bundle_manifest(archive, path, names):
    if BUNDLE_MANIFEST not in names:
        return None
    contents = read_bundle_member(archive, path, BUNDLE_MANIFEST)
    try:
        document = json.loads(contents.decode("utf-8"), object_pairs_hook=unique_json_object)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"{path}!{BUNDLE_MANIFEST}: invalid manifest JSON: {exc}") from exc
    version = document.get("schema_version") if isinstance(document, dict) else None
    if type(version) is not int or version != BUNDLE_MANIFEST_VERSION:
        raise ValueError(f"{path}!{BUNDLE_MANIFEST}: unsupported manifest schema_version {version!r}")
    files = document.get("files")
    if not isinstance(files, dict):
        raise ValueError(f"{path}!{BUNDLE_MANIFEST}: files must map paths to SHA-256 digests")
    fixed = set(BUNDLE_FIXED_FILES)
    if missing := fixed - files.keys():
        raise ValueError(f"{path}!{BUNDLE_MANIFEST}: missing required files {', '.join(sorted(missing))}")
    rules = files.keys() - fixed
    if not rules or any(not BUNDLE_RULE_PATH.fullmatch(name) for name in rules):
        raise ValueError(f"{path}!{BUNDLE_MANIFEST}: expected valid bundled rule member paths")
    if missing := files.keys() - names:
        raise ValueError(f"{path}: missing ZIP members declared in {BUNDLE_MANIFEST}: {', '.join(sorted(missing))}")
    if extra := names - files.keys() - {BUNDLE_MANIFEST}:
        raise ValueError(f"{path}: undeclared ZIP members: {', '.join(sorted(extra))}")
    for name, digest in files.items():
        if not isinstance(digest, str) or not SHA256_HEX.fullmatch(digest):
            raise ValueError(f"{path}!{BUNDLE_MANIFEST}: invalid SHA-256 for {name!r}")
    return {name: digest.lower() for name, digest in files.items()}


def verify_bundle_capture_summary(path, checksum, contents, manifest):
    summary = verify_capture_summary(f"{path}!{BUNDLE_FIXTURE}", checksum, f"{path}!{BUNDLE_CAPTURE_SUMMARY}", contents)
    if "bundle_manifest_version" in summary:
        version = summary["bundle_manifest_version"]
        if type(version) is not int or version != BUNDLE_MANIFEST_VERSION:
            raise ValueError(f"{path}!{BUNDLE_CAPTURE_SUMMARY}: unsupported bundle_manifest_version {version!r}")
        if manifest is None:
            raise ValueError(f"{path}: capture summary requires {BUNDLE_MANIFEST}")
    if "recording" in summary:
        recording = summary["recording"]
        if manifest is None or not isinstance(recording, dict):
            raise ValueError(f"{path}!{BUNDLE_CAPTURE_SUMMARY}: expected a recording with a bundle manifest")
        # A refreshed manifest alone must not silently relabel a replacement
        # rule set as the baseline used to record these checkpoints.
        names = bundled_rule_paths(len(manifest) - len(BUNDLE_FIXED_FILES))
        expected = [{"path": name, "sha256": manifest.get(name)} for name in names]
        if not all(name in manifest for name in names) or recording.get("rule_files") != expected:
            raise ValueError(f"{path}!{BUNDLE_CAPTURE_SUMMARY}: recorded rule_files do not match {BUNDLE_MANIFEST}")
        return names


def read_bundle_json(archive, path, name, manifest):
    contents = read_bundle_member(archive, path, name, manifest)
    try:
        return json.loads(contents.decode("utf-8"), parse_float=Decimal, object_pairs_hook=unique_json_object)
    except (ValueError, DecimalException, RecursionError) as exc:
        raise ValueError(f"{path}!{name}: invalid JSON: {exc}") from exc


def read_bundle_coverage(archive, path, manifest, policy):
    if manifest is None:
        raise ValueError(f"{path}: sample coverage verification requires {BUNDLE_MANIFEST}")

    config = read_bundle_json(archive, path, BUNDLE_CONFIG, manifest)
    matrix = read_bundle_json(archive, path, BUNDLE_MATRIX, manifest)
    try:
        (start, begin_ms), (end, end_ms) = capture_window(config)
        samples = capture_samples((matrix,), begin_ms, end_ms, allow_empty=True, allow_nonfinite=allow_nonfinite_samples(config))
    except (ValueError, TypeError, KeyError, AttributeError, DecimalException, OverflowError) as exc:
        raise ValueError(f"{path}: invalid raw capture for sample coverage: {exc}") from exc
    return build_coverage_report(samples, start, end, policy)


def read_bundle_fixture(archive, path, manifest, include_archived_rules):
    fixture_path = f"{path}!{BUNDLE_FIXTURE}"
    summary_path = f"{path}!{BUNDLE_CAPTURE_SUMMARY}"
    contents = read_bundle_member(archive, path, BUNDLE_FIXTURE, manifest)
    summary = read_bundle_member(archive, path, BUNDLE_CAPTURE_SUMMARY, manifest)
    checksum = manifest[BUNDLE_FIXTURE] if manifest is not None else hashlib.sha256(contents).hexdigest()
    recorded_paths = verify_bundle_capture_summary(path, checksum, summary, manifest)
    fixture = load_replay_fixture(fixture_path, contents, checksum, summary_path)
    rule_paths = fixture.data.get("rule_files")
    if not isinstance(rule_paths, list) or not rule_paths or any(
        not isinstance(name, str) or not BUNDLE_RULE_PATH.fullmatch(name) for name in rule_paths
    ) or len(rule_paths) != len(set(rule_paths)):
        raise ValueError(f"{fixture_path}: rule_files must list distinct bundled paths such as 'rules/rules-1.yml'")
    if recorded_paths is not None and rule_paths != recorded_paths:
        raise ValueError(f"{fixture_path}: rule_files do not match the recorded rules in {BUNDLE_CAPTURE_SUMMARY}")
    rules = []
    if include_archived_rules:
        rules = [read_bundle_member(archive, path, name, manifest) for name in rule_paths]
    return fixture, rules, rule_paths


def load_bundle_replay(
    path, *, repo=None, commit=None, include_archived_rules=True, coverage_policy=None, copy_bundle=None,
):
    with open_bundle_archive(path, repo=repo, commit=commit, copy_bundle=copy_bundle) as (archive, names):
        manifest = read_bundle_manifest(archive, path, names)
        fixture, rules, rule_paths = read_bundle_fixture(archive, path, manifest, include_archived_rules)
        coverage = read_bundle_coverage(archive, path, manifest, coverage_policy) if coverage_policy is not None else None
    return fixture, rules, {"path": str(path), "rule_files": rule_paths}, coverage


def replay_archived_rules(promtool, fixture, rules):
    # test_rule_version stages only the verified bytes under fresh local
    # filenames. Never pass rule paths supplied by a ZIP to promtool.
    with TemporaryDirectory(prefix="incident-replay-") as temporary:
        failures, = test_rule_version(promtool, [fixture], [rules], Path(temporary) / "archived")
    return {
        "passed": not failures, "matched": fixture.checkpoints - len(failures), "total": fixture.checkpoints,
        "mismatches": [
            {"group": group, "alertname": name, "offset_ms": offset}
            for group, name, offset in sorted(failures, key=lambda key: (key[0], key[2], key[1]))
        ],
    }


def verify_bundle(path, coverage_policy=None, *, repo=None, commit=None, copy_bundle=None, promtool=None):
    report = {"schema_version": 1, "bundle_path": str(path)}
    with open_bundle_archive(path, repo=repo, commit=commit, copy_bundle=copy_bundle) as (archive, names):
        manifest = read_bundle_manifest(archive, path, names)
        if manifest is None:
            raise ValueError(f"{path}: missing {BUNDLE_MANIFEST}; full verification requires a manifest")
        remaining = manifest.keys() - {BUNDLE_CAPTURE_SUMMARY}
        if promtool is None:
            summary = read_bundle_member(archive, path, BUNDLE_CAPTURE_SUMMARY, manifest)
            verify_bundle_capture_summary(path, manifest[BUNDLE_FIXTURE], summary, manifest)
        else:
            fixture, rules, rule_paths = read_bundle_fixture(archive, path, manifest, include_archived_rules=True)
            remaining -= {BUNDLE_FIXTURE, *rule_paths}
        if coverage_policy is not None:
            remaining -= {BUNDLE_CONFIG, BUNDLE_MATRIX}
        for name in manifest:
            if name in remaining:
                with archive.open(bundle_member_info(archive, path, name)) as content:
                    verify_bundle_member_hash(path, name, stream_sha256(content), manifest)
        report["verified_files"] = sorted(manifest)
        if coverage_policy is not None:
            report["coverage"] = read_bundle_coverage(archive, path, manifest, coverage_policy)
    # Do not start promtool until every member has passed integrity checks,
    # including files that the rule evaluation itself would not consume.
    if promtool is not None:
        report["replay"] = replay_archived_rules(promtool, fixture, rules)
    return report


def identify_alert_mismatches(fixture, cases):
    mismatches = {}
    for number, (case, group, known) in enumerate(
        zip(cases, fixture.data["tests"], fixture.checkpoint_keys), start=1,
    ):
        group_name = group.get("name", "")
        prefix = f"    name: {group_name},\n" if group_name else ""
        for failure in case.findall("./failure"):
            detail = failure.text or ""
            match = ALERT_MISMATCH.match(detail.removeprefix(prefix))
            if not match:
                raise ValueError(detail or "promtool reported an empty failure")
            name, time = match.groups()
            offset = duration_ms(time)
            identity = (number, name, offset)
            if (name, offset) not in known or identity in mismatches:
                raise ValueError(f"unexpected checkpoint failure in group {number}:\n{detail}")
            mismatches[identity] = detail
    return mismatches


def test_rule_version(promtool, fixtures, rule_sets, directory):
    directory.mkdir()
    staged_rules = {}
    next_rule = 1
    test_paths = []
    for index, (fixture, rules) in enumerate(zip(fixtures, rule_sets, strict=True), start=1):
        rules = tuple(rules)
        if rules not in staged_rules:
            rule_files = []
            for content in rules:
                filename = f"rules-{next_rule}.yml"
                (directory / filename).write_bytes(content)
                rule_files.append(filename)
                next_rule += 1
            staged_rules[rules] = rule_files
        test_path = directory / f"incident-{index}.test.yml"
        try:
            document = escape_prometheus_text(json.dumps({**fixture.data, "rule_files": staged_rules[rules]}, ensure_ascii=False))
        except TypeError as exc:
            raise ValueError(f"{fixture.path}: cannot stage fixture data: {exc}") from exc
        test_path.write_text(document, encoding="utf-8")
        test_paths.append(test_path)
    return run_rule_tests(promtool, fixtures, test_paths, directory)


def run_rule_tests(promtool, fixtures, test_paths, directory):
    """Read one JUnit case per test group, treating only known alert mismatches as data."""
    junit_path = directory / "results.xml"
    result = subprocess.run(
        [promtool, "test", "rules", f"--junit={junit_path}", *test_paths],
        capture_output=True, encoding="utf-8", errors="replace", check=False,
    )
    details = result.stderr.strip() or result.stdout.strip() or f"no usable JUnit results (exit {result.returncode})"
    for test_path, fixture in zip(test_paths, fixtures):
        details = details.replace(str(test_path), str(fixture.path))
    try:
        report = ElementTree.parse(junit_path).getroot()
    except (ElementTree.ParseError, OSError) as exc:
        raise ValueError(f"{directory.name} rules could not be tested:\n{details}") from exc
    suites = report.findall("./testsuite")
    if report.tag != "testsuites" or len(suites) != len(fixtures):
        raise ValueError(f"{directory.name} rules could not be tested:\n{details}")

    mismatches = []
    for suite, fixture, test_path in zip(suites, fixtures, test_paths):
        cases = suite.findall("./testcase")
        errors = [node.text or "" for node in suite.findall(".//error")]
        if (suite.get("name") != str(test_path) or len(cases) != len(fixture.data["tests"])
                or errors or suite.findall(".//skipped")):
            failures = [node.text or "" for node in suite.findall(".//failure")]
            diagnostics = "\n".join(errors + failures).strip() or details
            raise ValueError(f"{directory.name} rules could not be tested for {fixture.path}:\n{diagnostics}")
        # Only diagnostics that identify a known alert checkpoint are assertion mismatches.
        try:
            mismatches.append(identify_alert_mismatches(fixture, cases))
        except ValueError as exc:
            raise ValueError(f"{directory.name} rules could not be tested for {fixture.path}:\n{exc}") from exc
    if result.returncode != int(any(mismatches)):
        raise ValueError(f"{directory.name} rules could not be tested:\n{details}")
    return mismatches


def require_promtool(executable):
    promtool = shutil.which(executable)
    if not promtool:
        raise ValueError(f"promtool executable not found: {executable}")
    return promtool


def markdown_text(value):
    return "".join(f"&#{ord(char)};" if char in "<>&|`\r\n[]*_\\~" else char for char in str(value))


def markdown_code(value):
    return f"<code>{markdown_text(value)}</code>"


def parse_max_gap(value, *, option="--max-gap"):
    if value is None:
        return None
    try:
        max_gap_ms = duration_ms(value)
        # Validate the decimal representation used in coverage reports before replay.
        str(max_gap_ms)
    except ValueError as exc:
        raise ValueError(f"{option}: {exc}") from exc
    if max_gap_ms <= 0:
        raise ValueError(f"{option} requires a positive duration")
    return max_gap_ms


@dataclass(frozen=True)
class CoveragePolicy:
    max_gap_ms: int | None
    required_metrics: tuple[str, ...]


def parse_coverage_policy(max_gap, required_metrics, *, bundle=False):
    prefix = "--bundle-" if bundle else "--"
    max_gap_ms = parse_max_gap(max_gap, option=f"{prefix}max-gap")
    names = []
    for argument in required_metrics or ():
        name = argument
        if argument.startswith('"'):
            try:
                name = json.loads(argument)
            except ValueError as exc:
                raise ValueError(f"{prefix}require-metric requires a valid JSON-quoted metric name") from exc
        elif not BARE_COVERAGE_METRIC.fullmatch(argument):
            raise ValueError(f"{prefix}require-metric requires a metric name (JSON-quote spaces, leading digits or punctuation)")
        if not valid_prometheus_name(name):
            raise ValueError(f"{prefix}require-metric requires a nonempty UTF-8 metric name")
        names.append(name)
    if max_gap_ms is None and not names:
        return None
    return CoveragePolicy(max_gap_ms, tuple(dict.fromkeys(names)))


def longest_series_gap(row):
    interior = row["max_sample_gap"]
    return max(row["leading_gap_ms"], row["trailing_gap_ms"], interior["duration_ms"] if interior else 0)


def build_coverage_report(samples, start, end, policy):
    max_gap_ms = policy.max_gap_ms if policy is not None else None
    window = (end - start) // timedelta(milliseconds=1)

    def timestamp_at(offset):
        return (start + timedelta(milliseconds=offset)).isoformat()

    details = []
    for name, series in sorted(samples.items()):
        offsets = sorted(series.samples)
        first, last = offsets[0], offsets[-1]
        largest = max(pairwise(offsets), key=lambda pair: pair[1] - pair[0], default=None)
        gap = None
        if largest is not None:
            left, right = largest
            gap = {"start": timestamp_at(left), "end": timestamp_at(right), "duration_ms": right - left}
        detail = {
            "series": name,
            "sample_count": len(offsets),
            **nonfinite_summary(series.nonfinite_counts),
            "first_sample": timestamp_at(first),
            "last_sample": timestamp_at(last),
            "leading_gap_ms": first,
            "trailing_gap_ms": window - last,
            "max_sample_gap": gap,
        }
        if max_gap_ms is not None:
            detail["gap_exceeded"] = longest_series_gap(detail) > max_gap_ms
        details.append(detail)
    gate = None
    if max_gap_ms is not None:
        gate = {"max_gap_ms": max_gap_ms, "passed": bool(details) and not any(row["gap_exceeded"] for row in details)}
    report = {
        "schema_version": 1,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "series_count": len(details),
        "sample_count": sum(row["sample_count"] for row in details),
        **total_nonfinite_samples(samples),
        "series": details,
        "gate": gate,
    }
    if policy is not None and policy.required_metrics:
        observed = {series.labels["__name__"] for series in samples.values()}
        names = list(policy.required_metrics)
        missing = [name for name in names if name not in observed]
        report["required_metrics"] = {"names": names, "missing": missing, "passed": not missing}
    return report


def coverage_passed(report):
    return all(check["passed"] for check in (report["gate"], report.get("required_metrics")) if check is not None)


def coverage_gap_failure(report):
    limit = as_duration(report["gate"]["max_gap_ms"])
    worst = worst_coverage_series(report)
    if worst is None:
        return (f"--max-gap {limit} check failed. No float samples found in the capture window "
                f"from {report['start']} to {report['end']}.")

    duration = longest_series_gap(worst)
    interior = worst["max_sample_gap"]
    # Check intervals in capture order so equal durations identify the earliest gap.
    if duration == worst["leading_gap_ms"]:
        kind, start, end = "leading gap", report["start"], worst["first_sample"]
    elif interior is not None and duration == interior["duration_ms"]:
        kind, start, end = "inter-sample gap", interior["start"], interior["end"]
    else:
        kind, start, end = "trailing gap", worst["last_sample"], report["end"]
    exceeded = sum(row["gap_exceeded"] for row in report["series"])
    return (f"--max-gap {limit} exceeded in {exceeded} series. "
            f"The largest gap is {as_duration(duration)} in {worst['series']}. "
            f"The {kind} runs from {start} to {end}.")


def coverage_failures(report):
    problems = []
    gate = report["gate"]
    if gate is not None and not gate["passed"]:
        problems.append(coverage_gap_failure(report))
    if (required := report.get("required_metrics")) is not None and required["missing"]:
        problems.append(f"Missing required metrics: {', '.join(required['missing'])}.")
    return problems


def check_capture_coverage(samples, start, end, policy):
    if policy is None:
        return None
    report = build_coverage_report(samples, start, end, policy)
    problems = coverage_failures(report)
    if problems:
        raise ValueError(" ".join(problems))
    return report


def print_coverage_report(report):
    print("## Prometheus sample coverage\n")
    print(f"Capture window `{report['start']}` to `{report['end']}`.\n")
    print(f"{report['series_count']} observed series, {report['sample_count']} samples.\n")
    if counts := report.get("nonfinite_samples"):
        print(f"Observed non-finite samples ({format_nonfinite_counts(counts)}).\n")
    gate = report["gate"]
    if gate is not None:
        result = "Passed" if gate["passed"] else "Failed"
        print(f"Gap limit `{as_duration(gate['max_gap_ms'])}` **{result}**.\n")
        if not gate["passed"]:
            print(f"{markdown_text(coverage_gap_failure(report))}\n")
    if required := report.get("required_metrics"):
        names = ", ".join(markdown_code(name) for name in required["names"])
        result = "Passed" if required["passed"] else "Failed"
        print(f"Required metrics {names} **{result}**.\n")
        if required["missing"]:
            missing = ", ".join(markdown_code(name) for name in required["missing"])
            print(f"Missing required metrics {missing}.\n")
    if not report["series"]:
        if gate is None:
            print("No samples found in the capture window.")
        return
    columns = ["Series", "Samples", "First sample (UTC)", "Last sample (UTC)", "Start gap", "Longest sample gap", "End gap"]
    if gate is not None:
        columns.append("Gap check")
    print("| " + " | ".join(columns) + " |")
    print("| " + " | ".join(["---"] * len(columns)) + " |")
    for row in report["series"]:
        gap = row["max_sample_gap"]
        cells = [
            markdown_code(row["series"]), str(row["sample_count"]), row["first_sample"], row["last_sample"],
            as_duration(row["leading_gap_ms"]), as_duration(gap["duration_ms"]) if gap else "—",
            as_duration(row["trailing_gap_ms"]),
        ]
        if gate is not None:
            cells.append("Exceeded" if row["gap_exceeded"] else "Within limit")
        print("| " + " | ".join(cells) + " |")


def build_comparison_report(fixtures, before_failures, after_failures, revisions, gate, fixture_commit):
    count = sum(fixture.checkpoints for fixture in fixtures)
    summary = {
        "before": {"matched": count - sum(map(len, before_failures)), "total": count},
        "after": {"matched": count - sum(map(len, after_failures)), "total": count},
        "newly_failed": 0,
        "fixed": 0,
        "still_failing": 0,
    }
    fixture_results = []
    for fixture, baseline, candidate in zip(fixtures, before_failures, after_failures):
        changes = []
        for identity in sorted(baseline.keys() | candidate.keys()):
            group, name, offset = identity
            before_diagnostic = baseline.get(identity)
            after_diagnostic = candidate.get(identity)
            if before_diagnostic is None:
                change = "newly_failed"
            elif after_diagnostic is None:
                change = "fixed"
            else:
                change = "still_failing"
            summary[change] += 1
            changes.append({
                "group": group,
                "alertname": name,
                "offset_ms": offset,
                "change": change,
                "before_diagnostic": before_diagnostic,
                "after_diagnostic": after_diagnostic,
            })
        checks = fixture.checkpoints
        result = {
            "path": str(fixture.path),
            "before": {"matched": checks - len(baseline), "total": checks},
            "after": {"matched": checks - len(candidate), "total": checks},
            "changes": changes,
        }
        if fixture.sha256 is not None:
            result["sha256"] = fixture.sha256
        if fixture.capture_summary is not None:
            result["capture_summary"] = str(fixture.capture_summary)
        fixture_results.append(result)
    gate_passed = summary["after"]["matched"] == count if gate == "strict" else summary["newly_failed"] == 0
    report = {
        "schema_version": 1,
        "gate": {"mode": gate, "passed": gate_passed},
        "commits": {"before": revisions[0], "after": revisions[1]} if revisions else None,
        "summary": summary,
        "fixtures": fixture_results,
    }
    if fixture_commit is not None:
        report["fixture_commit"] = fixture_commit
    return report


def print_markdown_report(report):
    summary = report["summary"]
    fixtures = report["fixtures"]
    versions = ("before", "after")
    print("## Prometheus alert comparison\n")
    # A passing checkpoint gate can hide an independent timing or coverage failure.
    if report["gate"]["passed"] and (failures := failed_comparison_checks(report)):
        print(f"**Overall result — Failed** ({' and '.join(failures)})\n")
    commits = report["commits"]
    bundle = report.get("bundle")
    bundles = report.get("bundles")
    rule_paths = report.get("rule_files")
    if bundle or bundles:
        anchor = f" at Git commit `{commits['before']}`" if commits else ""
        if bundle:
            files = "the fixture" if rule_paths else "the baseline rules and fixture"
            print(f"Loaded {files} from bundle {markdown_code(bundle['path'])}{anchor}.\n")
        else:
            files = "fixtures" if rule_paths else "baseline rules and fixtures"
            print(f"Loaded {files} from {len(bundles)} bundles{anchor}.\n")
        if commits:
            if rule_paths:
                print(f"Read baseline rules from Git commit `{commits['before']}`.\n")
            print(f"Read proposed rules from Git commit `{commits['after']}`.\n")
    elif commits:
        print(f"Compared Git commits `{commits['before']}` and `{commits['after']}` (before and after).\n")
    if rule_paths:
        for version in versions:
            paths = ", ".join(markdown_code(path) for path in rule_paths[version])
            print(f"{version.title()} rule files {paths}.\n")
    if fixture_commit := report.get("fixture_commit"):
        print(f"Loaded fixtures from Git commit `{fixture_commit}`.\n")
    if "capture_summary" in fixtures[0]:
        print(f"Verified SHA-256 against capture summaries for {len(fixtures)} fixture(s).\n")
    gate = report["gate"]
    print(f"Gate `{gate['mode']}`: **{'Passed' if gate['passed'] else 'Failed'}**\n")
    print("| Rule version | Result | Checkpoints matched |\n| --- | --- | ---: |")
    for version in versions:
        matched, total = summary[version]["matched"], summary[version]["total"]
        print(f"| {version.title()} | {'Passed' if matched == total else 'Failed'} | {matched}/{total} |")
    if len(fixtures) > 1:
        print("\n| Incident fixture | Before | After |\n| --- | --- | --- |")
        for fixture in fixtures:
            cells = [markdown_code(fixture["path"])]
            for version in versions:
                matched, total = fixture[version]["matched"], fixture[version]["total"]
                cells.append(f"{'Passed' if matched == total else 'Failed'} ({matched}/{total})")
            print("| " + " | ".join(cells) + " |")
    if any(fixture["changes"] for fixture in fixtures):
        labels = {"newly_failed": "Newly failed", "fixed": "Fixed", "still_failing": "Still failing"}
        print("\n### Checkpoint changes\n")
        print("| Incident fixture | Group | Alert | Offset | Change |\n| --- | ---: | --- | --- | --- |")
        for fixture in fixtures:
            for change in fixture["changes"]:
                print(f"| {markdown_code(fixture['path'])} | {change['group']} | {markdown_code(change['alertname'])} "
                      f"| {as_duration(change['offset_ms'])} | {labels[change['change']]} |")
    for version in versions:
        if summary[version]["matched"] == summary[version]["total"]:
            continue
        print(f"\n### {version.title()} mismatches")
        for fixture in fixtures:
            key = f"{version}_diagnostic"
            failures = [item[key] for item in fixture["changes"] if item[key] is not None]
            if not failures:
                continue
            if len(fixtures) > 1:
                print(f"\n#### {markdown_code(fixture['path'])}")
            details = "\n\n".join(item.strip("\n") for item in failures)
            longest = max((len(run) for run in re.findall(r"`+", details)), default=0)
            fence = "`" * max(3, longest + 1)
            print(f"\n{fence}text\n{details}\n{fence}")


def print_alert_coverage(coverage):
    checks = coverage["checks"]
    covered = sum(check["status"] == "covered" for check in checks)
    verdict = "Passed" if coverage["passed"] else "Failed"
    print("\n## Alert rule coverage\n")
    print(f"Mode `{coverage['mode']}` **{verdict}** ({covered}/{len(checks)} alert names covered).\n")
    print("| Alert | Candidate rules | Checkpoints | Positive checkpoints | Result | Incident fixtures |")
    print("| --- | ---: | ---: | ---: | --- | --- |")
    for check in checks:
        paths = ", ".join(markdown_code(path) for path in check["fixtures"]) or "—"
        print(f"| {markdown_code(check['alertname'])} | {check['rule_count']} | {check['checkpoints']} "
              f"| {check['positive_checkpoints']} | {alert_coverage_result(check)} | {paths} |")


def worst_coverage_series(coverage):
    return max(coverage["series"], key=longest_series_gap, default=None)


def print_bundle_coverage_report(report):
    print("\n### Bundle sample coverage\n")
    if "policy" in report:
        print_bundle_coverage_policy(report)
    else:
        print_shared_bundle_coverage(report)
    for check in report["checks"]:
        coverage = check["coverage"]
        if coverage["gate"] is not None and not coverage["gate"]["passed"]:
            print(f"\n{markdown_code(check['path'])} — {markdown_text(coverage_gap_failure(coverage))}")


def print_shared_bundle_coverage(report):
    checks = report["checks"]
    show_gaps = "max_gap_ms" in report
    show_metrics = "required_metrics" in report
    columns = [("Bundle", "---")]
    if show_gaps:
        limit = as_duration(report["max_gap_ms"])
        passed = all(check["coverage"]["gate"]["passed"] for check in checks)
        print(f"Maximum sample gap `{limit}` **{'Passed' if passed else 'Failed'}**\n")
        columns.extend((("Largest gap", "---:"), ("Series", "---")))
    if show_metrics:
        names = ", ".join(markdown_code(name) for name in report["required_metrics"])
        passed = all(check["coverage"]["required_metrics"]["passed"] for check in checks)
        print(f"Required metrics {names} **{'Passed' if passed else 'Failed'}**\n")
        columns.append(("Missing required metrics", "---"))
    columns.append(("Result", "---"))
    for values in zip(*columns):
        print("| " + " | ".join(values) + " |")
    for check in checks:
        coverage = check["coverage"]
        cells = [markdown_code(check["path"])]
        if show_gaps:
            worst = worst_coverage_series(coverage)
            cells.append(as_duration(longest_series_gap(worst)) if worst else "No float samples")
            cells.append(markdown_code(worst["series"]) if worst else "—")
        if show_metrics:
            missing = ", ".join(markdown_code(name) for name in coverage["required_metrics"]["missing"])
            cells.append(missing or "—")
        cells.append("Passed" if coverage_passed(coverage) else "Failed")
        print("| " + " | ".join(cells) + " |")


def print_bundle_coverage_policy(report):
    origin = report["policy"]
    revision = f" at Git commit `{origin['commit']}`" if "commit" in origin else ""
    result = "Passed" if report["passed"] else "Failed"
    print(f"Coverage policy {markdown_code(origin['path'])}{revision} **{result}**\n")
    print("| Bundle | Largest gap / limit | Required metrics | Missing required metrics | Result |\n| --- | --- | --- | --- | --- |")
    for check in report["checks"]:
        coverage = check["coverage"]
        gap = "—"
        if gate := coverage["gate"]:
            worst = worst_coverage_series(coverage)
            largest = as_duration(longest_series_gap(worst)) if worst else "No float samples"
            gap = f"{largest} / {as_duration(gate['max_gap_ms'])}"
        metrics = coverage.get("required_metrics", {})
        names = ", ".join(markdown_code(name) for name in metrics.get("names", ())) or "—"
        missing = ", ".join(markdown_code(name) for name in metrics.get("missing", ())) or "—"
        result = "Passed" if coverage_passed(coverage) else "Failed"
        print(f"| {markdown_code(check['path'])} | {gap} | {names} | {missing} | {result} |")


def comparison_junit_suites(fixtures, report):
    zero_counts = {"errors": "0", "skipped": "0"}
    timelines = report.get("timeline_policy", {}).get("checks", ())
    if "timeline" in report:
        timelines = (report["timeline"],)
    bundle_coverage = report.get("bundle_coverage", {})
    coverage_checks = bundle_coverage.get("checks", ())
    coverage_test_count = coverage_junit_test_count(coverage_checks)
    alerts = report.get("alert_coverage", {}).get("checks", ())
    test_count = report["summary"]["after"]["total"] + len(timelines) + coverage_test_count + len(alerts)
    root = ElementTree.Element("testsuites", {
        "name": "incident-to-promtool", "tests": str(test_count), **zero_counts,
    })
    strict = report["gate"]["mode"] == "strict"
    failures = 0
    for fixture, result in zip(fixtures, report["fixtures"], strict=True):
        name = XML_INVALID.sub("\ufffd", result["path"])
        suite = ElementTree.SubElement(root, "testsuite", {
            "name": name, "tests": str(fixture.checkpoints), **zero_counts,
        })
        changes = {(change["group"], change["alertname"], change["offset_ms"]): change for change in result["changes"]}
        suite_failures = 0
        for group, checkpoints in enumerate(fixture.checkpoint_keys, start=1):
            for alert, offset in sorted(checkpoints):
                title = XML_INVALID.sub("\ufffd", f"{alert} @ {as_duration(offset)} [group {group}]")
                case = ElementTree.SubElement(suite, "testcase", {"classname": name, "name": title})
                change = changes.get((group, alert, offset))
                if change is None:
                    continue
                kind = change["change"]
                details = "\n\n".join(
                    f"{label}\n{change[key].strip()}" for label, key in (
                        ("Baseline", "before_diagnostic"), ("Proposed", "after_diagnostic"),
                    ) if change[key] is not None
                )
                if kind == "newly_failed" or (strict and kind == "still_failing"):
                    message = "Newly failed checkpoint" if kind == "newly_failed" else "Still failing checkpoint"
                    failure = ElementTree.SubElement(case, "failure", {"message": message, "type": kind})
                    failure.text = XML_INVALID.sub("\ufffd", details)
                    suite_failures += 1
                else:
                    message = "Fixed checkpoint." if kind == "fixed" else "Still failing. Allowed by the regressions gate."
                    ElementTree.SubElement(case, "system-out").text = XML_INVALID.sub("\ufffd", f"{message}\n\n{details}")
        suite.set("failures", str(suite_failures))
        failures += suite_failures
    if alerts:
        failures += add_alert_coverage_junit_suite(root, alerts, zero_counts)
    if timelines:
        timing_failures = sum(not timeline_passed(timeline) for timeline in timelines)
        suite = ElementTree.SubElement(root, "testsuite", {
            "name": "Alert firing delay", "tests": str(len(timelines)), "failures": str(timing_failures), **zero_counts,
        })
        for timeline in timelines:
            add_timeline_junit_case(suite, timeline)
        failures += timing_failures
    if coverage_checks:
        failures += add_coverage_junit_suite(root, coverage_checks, coverage_test_count, zero_counts)
    root.set("failures", str(failures))
    return root


def add_alert_coverage_junit_suite(root, checks, zero_counts):
    failures = sum(check["status"] != "covered" for check in checks)
    title = "Alert rule coverage"
    suite = ElementTree.SubElement(root, "testsuite", {
        "name": title, "tests": str(len(checks)), "failures": str(failures), **zero_counts,
    })
    for check in checks:
        case = ElementTree.SubElement(suite, "testcase", {
            "classname": title, "name": XML_INVALID.sub("\ufffd", check["alertname"]),
        })
        if check["status"] != "covered":
            failure = ElementTree.SubElement(case, "failure", {
                "type": check["status"], "message": alert_coverage_result(check),
            })
            failure.text = json.dumps(check, indent=2)
    return failures


def serialize_junit(root):
    ElementTree.indent(root)
    return ElementTree.tostring(root, encoding="utf-8", xml_declaration=True) + b"\n"


def build_junit_report(fixtures, report):
    return serialize_junit(comparison_junit_suites(fixtures, report))


def build_verification_junit_report(report):
    bundles = report.get("bundles", (report,))
    replays = [bundle for bundle in bundles if "replay" in bundle]
    coverage_checks = [
        {"path": bundle["bundle_path"], "coverage": bundle["coverage"]} for bundle in bundles if "coverage" in bundle
    ]
    coverage_test_count = coverage_junit_test_count(coverage_checks)
    errors = sum(bundle.get("status") == "error" for bundle in bundles)
    root = ElementTree.Element("testsuites", {
        "name": "incident-to-promtool", "tests": str(len(bundles) + coverage_test_count + len(replays)),
        "errors": str(errors), "skipped": "0",
    })
    suite = ElementTree.SubElement(root, "testsuite", {
        "name": "Bundle integrity", "tests": str(len(bundles)), "failures": "0", "errors": str(errors), "skipped": "0",
    })
    for bundle in bundles:
        case = ElementTree.SubElement(suite, "testcase", {
            "classname": XML_INVALID.sub("\ufffd", bundle["bundle_path"]), "name": "Bundle integrity",
        })
        if bundle.get("status") == "error":
            error = ElementTree.SubElement(case, "error", {"type": "bundle-verification", "message": "Could not verify bundle"})
            error.text = XML_INVALID.sub("\ufffd", bundle["error"])
    failures = 0
    if coverage_checks:
        failures = add_coverage_junit_suite(root, coverage_checks, coverage_test_count, {"errors": "0", "skipped": "0"})
    if replays:
        failed = sum(not bundle["replay"]["passed"] for bundle in replays)
        failures += failed
        suite = ElementTree.SubElement(root, "testsuite", {
            "name": "Bundle replay", "tests": str(len(replays)), "failures": str(failed), "errors": "0", "skipped": "0",
        })
        for bundle in replays:
            case = ElementTree.SubElement(suite, "testcase", {
                "classname": XML_INVALID.sub("\ufffd", bundle["bundle_path"]), "name": "Bundle replay",
            })
            if not bundle["replay"]["passed"]:
                message = XML_INVALID.sub("\ufffd", replay_result_text(bundle["replay"]))
                failure = ElementTree.SubElement(case, "failure", {"type": "bundle-replay", "message": message})
                failure.text = message
    root.set("failures", str(failures))
    return serialize_junit(root)


def coverage_junit_test_count(checks):
    return sum(
        criterion is not None for check in checks
        for criterion in (check["coverage"]["gate"], check["coverage"].get("required_metrics"))
    )


def add_coverage_junit_suite(root, checks, test_count, zero_counts):
    suite = ElementTree.SubElement(root, "testsuite", {
        "name": "Bundle sample coverage", "tests": str(test_count), "failures": "0", **zero_counts,
    })
    failures = 0
    for check in checks:
        coverage = check["coverage"]
        path = XML_INVALID.sub("\ufffd", check["path"])
        if coverage["gate"] is not None:
            failures += add_gap_junit_case(suite, path, coverage)
        if required := coverage.get("required_metrics"):
            case = ElementTree.SubElement(suite, "testcase", {"classname": path, "name": "Required metrics"})
            if not required["passed"]:
                failure = ElementTree.SubElement(case, "failure", {"message": "Required metrics missing", "type": "required-metrics"})
                failure.text = f"Missing required metrics: {', '.join(required['missing'])}."
                failures += 1
    suite.set("failures", str(failures))
    return failures


def add_gap_junit_case(suite, path, coverage):
    gate = coverage["gate"]
    limit = as_duration(gate["max_gap_ms"])
    case = ElementTree.SubElement(suite, "testcase", {"classname": path, "name": f"Maximum sample gap ({limit})"})
    if gate["passed"]:
        return 0
    failure = ElementTree.SubElement(case, "failure", {"message": "Bundle sample coverage failed", "type": "max-gap"})
    failure.text = XML_INVALID.sub("\ufffd", coverage_gap_failure(coverage))
    return 1


TIMELINE_GATE_KEYS = (
    "gate", "deadline_gate", "resolution_gate", "refire_gate", "quiet_gate", "instance_gate", "distinct_instance_gate",
)


def add_timeline_junit_case(suite, timeline):
    limits = []
    if delay := timeline.get("gate"):
        limits.append(f"max delay {as_duration(delay['max_delay_ms'])}")
    if deadline := timeline.get("deadline_gate"):
        limits.append(f"fire by {as_duration(deadline['fire_by_ms'])}")
    if resolution := timeline.get("resolution_gate"):
        limits.append(f"resolve by {as_duration(resolution['resolve_by_ms'])}")
    if refires := timeline.get("refire_gate"):
        limits.append(f"max refires {refires['max_refires']}")
    if quiet := timeline.get("quiet_gate"):
        limits.append(f"quiet through {as_duration(quiet['quiet_through_ms'])}")
    if instances := timeline.get("instance_gate"):
        limits.append(f"max firing instances {instances['max_firing_instances']}")
    if distinct := timeline.get("distinct_instance_gate"):
        limits.append(f"max distinct instances {distinct['max_distinct_instances']}")
    title = f"{timeline_alert_label(timeline)} ({', '.join(limits)})"
    case = ElementTree.SubElement(suite, "testcase", {
        "classname": XML_INVALID.sub("\ufffd", timeline["fixture_path"]),
        "name": XML_INVALID.sub("\ufffd", title),
    })
    if timeline_passed(timeline):
        return
    if len(limits) > 1:
        message, kind = "Alert timing gate failed", "timing"
        details = {key: timeline[key] for key in TIMELINE_GATE_KEYS if key in timeline}
        details["passed"] = False
    elif distinct:
        message, kind, details = "Too many distinct alert instances", "max-distinct-instances", distinct
    elif instances:
        message, kind, details = "Too many firing alert instances", "max-firing-instances", instances
    elif quiet:
        message, kind, details = "Unexpected alert firing during quiet period", "quiet-through", quiet
    elif refires:
        message, kind, details = "Alert refire gate failed", "max-refires", refires
    elif resolution:
        message, kind, details = "Alert resolution deadline gate failed", "resolve-by", resolution
    elif deadline:
        message, kind, details = "Alert firing deadline gate failed", "fire-by", deadline
    else:
        message, kind, details = "Alert firing delay gate failed", "max-delay", delay
    failure = ElementTree.SubElement(case, "failure", {"message": message, "type": kind})
    failure.text = json.dumps(details, indent=2)


def validate_report_paths(json_report, junit_report):
    if (json_report is not None and junit_report is not None
            and os.path.realpath(json_report) == os.path.realpath(junit_report)):
        raise ValueError("JSON and JUnit reports require distinct output paths")


def write_reports(report, json_report, junit_report, junit_document, *, staged_outputs=()):
    """Publish reports and any caller-staged (label, destination, source) files together."""
    reports = []
    if json_report is not None:
        reports.append(("JSON report", json_report, json_document(report)))
    if junit_report is not None:
        reports.append(("JUnit report", junit_report, junit_document))
    with ExitStack() as resources:
        staged = []
        for kind, destination, document in reports:
            with resources.enter_context(staged_output_file(destination, "wb")) as output:
                output.write(document)
            staged.append((kind, destination, Path(output.name)))
        staged.extend(staged_outputs)

        published = []
        try:
            for kind, destination, source in staged:
                try:
                    os.link(source, destination)
                except FileExistsError as exc:
                    raise ValueError(f"{kind} already exists: {destination}") from exc
                published.append((source, destination))
        except BaseException:
            for source, destination in reversed(published):
                with suppress(OSError):
                    if os.path.samestat(source.stat(), destination.lstat()):
                        destination.unlink()
            raise


def comparison_probes(timelines):
    # All comparison checks start at zero. Label filters and gates use the
    # same observed alert instances for a given fixture, alert and time range.
    return {(index, check.alertname, check.start, check.end): check.probes for index, check in timelines}


def comparison_replay_inputs(fixtures, baseline_rule_sets, timelines):
    if not timelines:
        return fixtures, baseline_rule_sets
    # Stage timing probes beside the checkpoint fixtures using the same rule bytes.
    probes = comparison_probes(timelines)
    return (
        [*fixtures, *probes.values()],
        [*baseline_rule_sets, *(baseline_rule_sets[index] for index, *_ in probes)],
    )


def evaluated_comparison_report(
    fixtures, before_failures, after_failures, revisions, gate, fixture_commit,
    *, bundles=(), rule_paths=None, show_rule_paths=True, timelines=(), timeline_policy=None,
    bundle_coverage=None, fixture_inputs=None, alert_coverage=None,
):
    fixture_count = len(fixtures)
    timing_reports = []
    observations = {
        key: (before, after) for key, before, after in zip(
            comparison_probes(timelines), before_failures[fixture_count:], after_failures[fixture_count:], strict=True,
        )
    }
    for index, timeline in timelines:
        before_probes, after_probes = observations[index, timeline.alertname, timeline.start, timeline.end]
        timing_report = build_timeline_report(timeline, before_probes, after_probes)
        add_timeline_provenance(
            timing_report, timeline.fixture, revisions, rule_paths, fixture_commit,
            bundle=bundles[index] if bundles else None,
        )
        timing_reports.append(timing_report)
    report = build_comparison_report(
        fixtures, before_failures[:fixture_count], after_failures[:fixture_count], revisions, gate, fixture_commit,
    )
    if fixture_inputs is not None:
        report["fixture_inputs_sha256"] = fixture_inputs.sha256()
        report["fixture_inputs"] = fixture_inputs.files
    if len(bundles) == 1:
        report["bundle"] = bundles[0]
    elif bundles:
        report["bundles"] = list(bundles)
    if bundle_coverage is not None:
        report["bundle_coverage"] = bundle_coverage
    if alert_coverage is not None:
        report["alert_coverage"] = alert_coverage
    if show_rule_paths and rule_paths is not None:
        report["rule_files"] = rule_paths
    if timeline_policy is not None:
        timing_passed = all(timeline_passed(timing_report) for timing_report in timing_reports)
        report["timeline_policy"] = {**timeline_policy, "passed": timing_passed, "checks": timing_reports}
    elif timing_reports:
        report["timeline"] = timing_reports[0]
    return report


def failed_comparison_checks(report):
    failures = []
    if not report["gate"]["passed"]:
        failures.append("checkpoints")
    if "alert_coverage" in report and not report["alert_coverage"]["passed"]:
        failures.append("alert rule coverage")
    if (("timeline" in report and not timeline_passed(report["timeline"]))
            or ("timeline_policy" in report and not report["timeline_policy"]["passed"])):
        failures.append("alert timing")
    if "bundle_coverage" in report and not report["bundle_coverage"]["passed"]:
        failures.append("sample coverage")
    return failures


def comparison_passed(report):
    return not failed_comparison_checks(report)


def print_comparison_markdown(report):
    print_markdown_report(report)
    if "alert_coverage" in report:
        print_alert_coverage(report["alert_coverage"])
    if "bundle_coverage" in report:
        print_bundle_coverage_report(report["bundle_coverage"])
    if "timeline_policy" in report:
        print_timeline_policy(report["timeline_policy"])
    elif "timeline" in report:
        print()
        print_timeline_report(report["timeline"])


def compare(
    fixtures, baseline_rule_sets, after, executable, revisions, gate, json_report, fixture_commit,
    *, bundles=(), junit_report=None, rule_paths=None, show_rule_paths=True, timelines=(), timeline_policy=None,
    bundle_coverage=None, fixture_inputs=None, alert_coverage_mode=None,
):
    validate_report_paths(json_report, junit_report)
    alert_coverage = check_alert_coverage(fixtures, after, alert_coverage_mode)
    promtool = require_promtool(executable)
    replay_fixtures, replay_baselines = comparison_replay_inputs(fixtures, baseline_rule_sets, timelines)
    with TemporaryDirectory() as temporary:
        path = Path(temporary)
        before_failures = test_rule_version(promtool, replay_fixtures, replay_baselines, path / "before")
        after_failures = test_rule_version(promtool, replay_fixtures, [after] * len(replay_fixtures), path / "after")
    report = evaluated_comparison_report(
        fixtures, before_failures, after_failures, revisions, gate, fixture_commit, bundles=bundles,
        rule_paths=rule_paths, show_rule_paths=show_rule_paths, timelines=timelines, timeline_policy=timeline_policy,
        bundle_coverage=bundle_coverage, fixture_inputs=fixture_inputs, alert_coverage=alert_coverage,
    )
    if json_report is not None or junit_report is not None:
        junit_document = build_junit_report(fixtures, report) if junit_report is not None else None
        write_reports(report, json_report, junit_report, junit_document)
    print_comparison_markdown(report)
    return int(not comparison_passed(report))


def add_report_paths(parser):
    parser.add_argument("--json-report", type=Path, help="also write a machine-readable report to this new path")
    parser.add_argument("--junit-report", type=Path, help="also write a JUnit XML report to this new path")


def add_comparison_report_options(parser):
    parser.add_argument("--promtool", default="promtool", help="promtool executable or path")
    add_report_paths(parser)
    parser.add_argument(
        "--alert-coverage", choices=ALERT_COVERAGE_MODES,
        help="require a candidate rule for each checkpoint alert name (referenced), also require checkpoints "
             "for every candidate alert (all), or require positive expectations for each name (positive). "
             "Requires the review extra.",
    )
    parser.add_argument(
        "--gate", choices=("strict", "regressions"), default="strict",
        help="fail on any proposed mismatch or only on newly failing checkpoints (default: strict)",
    )


def add_rule_comparison_options(parser):
    parser.add_argument("--before", type=Path, action="append", help="baseline rule file (repeatable)")
    parser.add_argument("--after", type=Path, action="append", help="proposed rule file (repeatable)")
    parser.add_argument("--before-ref", help="baseline Git ref or commit")
    parser.add_argument("--after-ref", help="proposed Git ref or commit")
    parser.add_argument("--rule-file", action="append", help="repository-root-relative path present in both commits (repeatable)")
    parser.add_argument("--before-rule-file", action="append", help="repository-root-relative rule path at --before-ref (repeatable)")
    parser.add_argument("--after-rule-file", action="append", help="repository-root-relative rule path at --after-ref (repeatable)")
    parser.add_argument("--repo", type=Path, help="Git repository for ref comparison (default: current directory)")
    parser.add_argument("--fixture-ref", help="read test fixtures and capture summaries from this Git ref (Git comparison only)")
    parser.add_argument(
        "--rule-format", choices=("prometheus", "kubernetes"), default="prometheus",
        help="input rule format for both versions (default: prometheus)",
    )


@dataclass(frozen=True)
class ComparisonRuleSources:
    before: list[tuple[str, bytes]]
    after: list[tuple[str, bytes]]
    repo: Path | None = None
    revisions: tuple[str, str] | None = None
    fixture_commit: str | None = None
    rule_paths: dict[str, list[str]] | None = None


def load_comparison_rules(parser, args):
    scoped_paths = args.before_rule_file is not None or args.after_rule_file is not None
    git_mode = scoped_paths or any(value is not None for value in (args.before_ref, args.after_ref, args.rule_file, args.repo))
    if args.fixture_ref is not None and not git_mode:
        parser.error("--fixture-ref requires Git rule comparison")
    if not git_mode:
        if not (args.before and args.after):
            parser.error("file comparison requires both --before and --after")
        return ComparisonRuleSources(read_rule_sources(args.before), read_rule_sources(args.after))

    if args.before or args.after:
        parser.error("choose either --before and --after or Git ref comparison options")
    if not (args.before_ref and args.after_ref):
        parser.error("Git comparison requires --before-ref and --after-ref")
    if scoped_paths and args.rule_file:
        parser.error("choose either --rule-file or the --before-rule-file and --after-rule-file lists")
    if scoped_paths and not (args.before_rule_file and args.after_rule_file):
        parser.error("provide both --before-rule-file and --after-rule-file lists")
    if not (scoped_paths or args.rule_file):
        parser.error("provide --rule-file or both --before-rule-file and --after-rule-file lists")

    repo = args.repo or Path.cwd()
    revisions = (resolve_commit(repo, args.before_ref), resolve_commit(repo, args.after_ref))
    fixture_commit = resolve_commit(repo, args.fixture_ref) if args.fixture_ref is not None else None
    before_paths = args.before_rule_file if scoped_paths else args.rule_file
    after_paths = args.after_rule_file if scoped_paths else args.rule_file
    return ComparisonRuleSources(
        read_committed_rules(repo, revisions[0], before_paths), read_committed_rules(repo, revisions[1], after_paths),
        repo=repo, revisions=revisions, fixture_commit=fixture_commit,
        rule_paths={"before": before_paths, "after": after_paths},
    )


def comparison_rule_bytes(sources, rule_format):
    if rule_format == "kubernetes":
        from kubernetes_rules import convert_manifests

        return convert_manifests(sources)
    return [content for _, content in sources]


def timeline_probes(fixture, alertname, start, end, *, probe_from_zero=False, tick_budget=None):
    try:
        evaluation = duration_ms(fixture.data.get("evaluation_interval"))
    except ValueError as exc:
        raise ValueError(f"{fixture.path}: invalid or missing evaluation_interval") from exc
    if not 0 < evaluation <= MAX_PROMTOOL_DURATION_MS:
        raise ValueError(f"{fixture.path}: evaluation_interval must be a positive supported duration")
    if start > end or end > MAX_PROMTOOL_DURATION_MS:
        raise ValueError("the timeline range requires start <= end and an end within promtool's supported duration")
    if start % evaluation or end % evaluation:
        raise ValueError("--start and --end must align with the fixture's evaluation ticks")

    selected_groups = [
        number for number, keys in enumerate(fixture.checkpoint_keys, start=1)
        if any(name == alertname for name, _ in keys)
    ]
    if not selected_groups:
        raise ValueError(f"{fixture.path}: no checkpoints for alert {alertname!r}")
    evaluation_ticks = len(selected_groups) * (end // evaluation + 1)
    if evaluation_ticks > (MAX_TIMELINE_TICKS if tick_budget is None else tick_budget):
        limit = f"more than {MAX_TIMELINE_TICKS:,} evaluation ticks per rule version"
        if tick_budget is not None:
            raise ValueError(f"timeline policy would simulate {limit}; shorten one or more check end values")
        raise ValueError(f"timeline would simulate {limit}; shorten --end")

    # An empty expected alert set differs from Promtool's result exactly at firing ticks.
    ticks = range(0 if probe_from_zero else start, end + 1, evaluation)
    checks = [{"alertname": alertname, "eval_time": as_duration(offset), "exp_alerts": []} for offset in ticks]
    groups = [
        {**fixture.data["tests"][number - 1], "alert_rule_test": checks}
        for number in selected_groups
    ]
    keys = {(alertname, offset) for offset in ticks}
    probes = ReplayFixture(fixture.path, {**fixture.data, "tests": groups}, [keys] * len(groups), None, None)
    return probes, selected_groups, evaluation, evaluation_ticks


def validate_match_labels(value):
    if not isinstance(value, dict) or not value:
        raise ValueError("match_labels must be a nonempty object of exact alert labels")
    for key, label_value in value.items():
        if not valid_prometheus_name(key) or not isinstance(label_value, str) or not label_value:
            raise ValueError("match_labels requires nonempty UTF-8 label names and string values")
        if key in ("alertname", "__name__"):
            raise ValueError(f"match_labels cannot select the reserved label {key!r}")
        utf8_text(label_value, f"match_labels[{key!r}]")
    return dict(sorted(value.items()))


def parse_match_labels(arguments):
    if not arguments:
        return None
    labels = {}
    for argument in arguments:
        key, separator, value = argument.partition("=")
        if not separator:
            raise ValueError("each match-label requires NAME=VALUE")
        if key in labels:
            raise ValueError(f"duplicate match-label name {key!r}")
        labels[key] = value
    return validate_match_labels(labels)


def timeline_alert_label(check):
    alertname = check["alertname"]
    if not (labels := check.get("match_labels")):
        return alertname
    pairs = [f"{promql_label_name(key)}={promql_string_literal(value)}" for key, value in sorted(labels.items())]
    return alertname + "{" + ",".join(pairs) + "}"


@dataclass
class FiringObservations:
    ticks: list[tuple[int, int]] = field(default_factory=list)
    distinct: int = 0
    varying_labels: list[str] = field(default_factory=list)
    first_excess_offset_ms: int | None = None
    first_excess_count: int | None = None


def firing_observations(mismatches, timeline):
    """Process each group in time order, even when promtool lists failures out of order."""
    from timeline_labels import firing_identities, firing_labels_match, varying_label_names

    groups = [[] for _ in timeline.group_numbers]
    for group, alertname, offset in mismatches:
        groups[group - 1].append((offset, alertname))
    limit = timeline.max_distinct_instances
    for group, probes in enumerate(groups, start=1):
        result = FiringObservations()
        seen = set()
        for offset, alertname in sorted(probes):
            # A mismatch with an empty expectation already proves firing.
            count = 1
            if limit is not None or timeline.max_firing_instances is not None:
                current = firing_identities(mismatches[group, alertname, offset], alertname, timeline.match_labels)
                count = len(current)
                if limit is not None:
                    seen.update(current)
                    if len(seen) > limit and result.first_excess_offset_ms is None:
                        result.first_excess_offset_ms = offset
                        result.first_excess_count = len(seen)
            elif timeline.match_labels is not None:
                detail = mismatches[group, alertname, offset]
                if not firing_labels_match(detail, alertname, timeline.match_labels):
                    continue
            if count:
                result.ticks.append((offset, count))
        result.distinct = len(seen)
        result.varying_labels = varying_label_names(seen)
        yield result


def firing_intervals(firing, evaluation):
    intervals = []
    for offset in firing:
        if intervals and offset == intervals[-1]["end_offset_ms"] + evaluation:
            intervals[-1]["end_offset_ms"] = offset
        else:
            intervals.append({"start_offset_ms": offset, "end_offset_ms": offset})
    return intervals


def firing_timeline(firing, evaluation):
    return {
        "first_firing_offset_ms": firing[0] if firing else None,
        "firing_ticks": len(firing),
        "firing_intervals": firing_intervals(firing, evaluation),
    }


def firing_delta(before, after):
    return after - before if before is not None and after is not None else None


def timeline_delay_result(group, baseline, candidate, max_delay):
    first_before = baseline[0] if baseline else None
    first_after = candidate[0] if candidate else None
    delta = firing_delta(first_before, first_after)
    if first_before is None:
        status = "no_baseline"
    elif first_after is None:
        status = "missing_after"
    elif delta > max_delay:
        status = "delayed"
    else:
        status = "passed"
    return {
        "group": group,
        "status": status,
        "before_first_firing_offset_ms": first_before,
        "after_first_firing_offset_ms": first_after,
        "first_firing_delta_ms": delta,
    }


def timeline_deadline_result(group, candidate, fire_by):
    first_after = candidate[0] if candidate else None
    if first_after is None:
        status = "missing_after"
    elif first_after > fire_by:
        status = "late"
    else:
        status = "passed"
    return {"group": group, "status": status, "after_first_firing_offset_ms": first_after}


def timeline_quiet_result(group, baseline, candidate, quiet_through):
    # Offsets are sorted and contain one observation per firing tick, even
    # when multiple alert instances match at that tick.
    before = bisect_right(baseline, quiet_through)
    after = bisect_right(candidate, quiet_through)
    return {
        "group": group,
        "status": "unexpected_firing" if after else "passed",
        "before_firing_ticks": before,
        "after_firing_ticks": after,
        "before_first_firing_offset_ms": baseline[0] if before else None,
        "after_first_firing_offset_ms": candidate[0] if after else None,
    }


def last_firing_and_resolution(offsets, evaluation, end):
    if not offsets:
        return None, None
    last = offsets[-1]
    return last, last + evaluation if last < end else None


def timeline_resolution_result(group, baseline, candidate, evaluation, end, resolve_by):
    before_last, before_resolved = last_firing_and_resolution(baseline, evaluation, end)
    after_last, after_resolved = last_firing_and_resolution(candidate, evaluation, end)
    if after_last is None:
        status = "missing_after"
    elif after_resolved is None:
        status = "still_firing"
    elif after_resolved > resolve_by:
        status = "late"
    else:
        status = "passed"
    return {
        "group": group, "status": status,
        "before_last_firing_offset_ms": before_last, "before_resolved_offset_ms": before_resolved,
        "after_last_firing_offset_ms": after_last, "after_resolved_offset_ms": after_resolved,
    }


def timeline_refire_result(group, baseline, candidate, max_refires):
    before_refires = len(baseline) - 1 if baseline else None
    after_refires = len(candidate) - 1 if candidate else None
    excess_offset = None
    if after_refires is None:
        status = "missing_after"
    elif after_refires > max_refires:
        status = "too_many_refires"
        excess_offset = candidate[max_refires + 1]["start_offset_ms"]
    else:
        status = "passed"
    return {
        "group": group, "status": status, "before_refires": before_refires, "after_refires": after_refires,
        "first_excess_refire_offset_ms": excess_offset,
    }


def timeline_instance_result(group, before, after, limit):
    # Only firing ticks are stored. max keeps the first occurrence on ties.
    def peak(observations):
        return max(observations, key=lambda tick: tick[1], default=(None, 0))

    before_time, before_peak = peak(before)
    after_time, after_peak = peak(after)
    excess = [(offset, count) for offset, count in after if count > limit]
    first_time, first_count = excess[0] if excess else (None, None)
    return {
        "group": group, "status": "too_many_instances" if excess else "passed",
        "before_peak": before_peak, "before_peak_offset_ms": before_time,
        "after_peak": after_peak, "after_peak_offset_ms": after_time,
        "first_excess_offset_ms": first_time, "first_excess_count": first_count, "excess_ticks": len(excess),
    }


def timeline_distinct_instance_result(group, before, after, limit):
    return {
        "group": group, "status": "too_many_distinct_instances" if after.distinct > limit else "passed",
        "before_distinct": before.distinct, "after_distinct": after.distinct,
        "before_varying_labels": before.varying_labels, "after_varying_labels": after.varying_labels,
        "first_excess_offset_ms": after.first_excess_offset_ms, "first_excess_count": after.first_excess_count,
    }


@dataclass(frozen=True)
class TimelineReplay:
    fixture: ReplayFixture
    probes: ReplayFixture
    group_numbers: list[int]
    evaluation: int
    evaluation_ticks: int
    alertname: str
    start: int
    end: int
    max_delay: int | None
    fire_by: int | None
    deadline_groups: set[int]
    resolve_by: int | None = None
    max_refires: int | None = None
    match_labels: dict[str, str] | None = None
    quiet_through: int | None = None
    max_firing_instances: int | None = None
    max_distinct_instances: int | None = None


def has_positive_checkpoint(checkpoint, alertname, match_labels):
    expected = checkpoint.get("exp_alerts")
    if checkpoint["alertname"] != alertname or not isinstance(expected, list) or not expected:
        return False
    if match_labels is None:
        return True
    return any(
        isinstance(alert, dict) and isinstance(labels := alert.get("exp_labels"), dict)
        and match_labels.items() <= labels.items()
        for alert in expected
    )


def prepare_timeline(
    fixture, alertname, start, end, max_delay, *, fire_by=None, resolve_by=None, max_refires=None, tick_budget=None,
    match_labels=None, quiet_through=None, max_firing_instances=None, max_distinct_instances=None,
):
    deadline_groups = set()
    if fire_by is not None and fire_by > end:
        raise ValueError("the fire-by deadline must be at or before the timeline end")
    if resolve_by is not None and resolve_by > end:
        raise ValueError("the resolve-by deadline must be at or before the timeline end")
    if quiet_through is not None and quiet_through > end:
        raise ValueError("quiet-through must be at or before the timeline end")
    if max_refires is not None and (type(max_refires) is not int or max_refires < 0):
        raise ValueError("max-refires must be a nonnegative integer")
    positive_checks = [name for name, value in (("fire-by", fire_by), ("resolve-by", resolve_by),
                                                ("max-refires", max_refires)) if value is not None]
    instance_limits = (("max-firing-instances", max_firing_instances), ("max-distinct-instances", max_distinct_instances))
    for name, limit in instance_limits:
        if limit is not None and (type(limit) is not int or limit < 0):
            raise ValueError(f"{name} must be a nonnegative integer")
        if limit == 0 and (positive_checks or max_delay is not None):
            option = positive_checks[0] if positive_checks else "max-delay"
            raise ValueError(f"{name} 0 cannot be combined with {option}, which requires firing")
    if positive_checks:
        deadline_groups = {
            number for number, group in enumerate(fixture.data["tests"], start=1)
            if any(has_positive_checkpoint(checkpoint, alertname, match_labels) for checkpoint in group["alert_rule_test"])
        }
        if not deadline_groups:
            option = positive_checks[0]
            selected = timeline_alert_label({"alertname": alertname, "match_labels": match_labels})
            raise ValueError(f"{fixture.path}: {option} requires at least one positive checkpoint for alert {selected!r}")
    probes, group_numbers, evaluation, evaluation_ticks = timeline_probes(
        fixture, alertname, start, end,
        probe_from_zero=(max_delay is not None or quiet_through is not None
                         or any(limit is not None for _, limit in instance_limits) or bool(deadline_groups)),
        tick_budget=tick_budget,
    )
    if quiet_through is not None:
        # A nominal gap between the two limits might contain no evaluation.
        first_allowed = (quiet_through // evaluation + 1) * evaluation
        if fire_by is not None and first_allowed > fire_by:
            raise ValueError("quiet-through must leave a firing tick at or before fire-by")
        if resolve_by is not None and first_allowed + evaluation > resolve_by:
            raise ValueError("quiet-through must leave time for firing and clearing by resolve-by")
        if max_refires is not None and first_allowed > end:
            raise ValueError("quiet-through must leave a firing tick for max-refires")
        if max_delay is not None and first_allowed > end:
            raise ValueError("quiet-through must leave a firing tick for max-delay")
    return TimelineReplay(
        fixture, probes, group_numbers, evaluation, evaluation_ticks, alertname, start, end, max_delay,
        fire_by, deadline_groups, resolve_by=resolve_by, max_refires=max_refires,
        match_labels=match_labels, quiet_through=quiet_through,
        max_firing_instances=max_firing_instances, max_distinct_instances=max_distinct_instances,
    )


def build_timeline_report(timeline, before, after):
    group_numbers = timeline.group_numbers
    start, evaluation, max_delay = timeline.start, timeline.evaluation, timeline.max_delay
    groups = []
    gate_groups = []
    deadline_results = []
    resolution_results = []
    refire_results = []
    quiet_results = []
    instance_results = []
    distinct_results = []
    for number, original, proposed in zip(
        group_numbers, firing_observations(before, timeline), firing_observations(after, timeline), strict=True,
    ):
        before_ticks, after_ticks = original.ticks, proposed.ticks
        if timeline.max_distinct_instances is not None:
            distinct_results.append(timeline_distinct_instance_result(
                number, original, proposed, timeline.max_distinct_instances,
            ))
        if timeline.max_firing_instances is not None:
            instance_results.append(timeline_instance_result(
                number, before_ticks, after_ticks, timeline.max_firing_instances,
            ))
        before_offsets = [offset for offset, _ in before_ticks]
        after_offsets = [offset for offset, _ in after_ticks]
        baseline = firing_timeline([offset for offset in before_offsets if offset >= start], evaluation)
        candidate = firing_timeline([offset for offset in after_offsets if offset >= start], evaluation)
        groups.append({
            "group": number, "before": baseline, "after": candidate,
            "first_firing_delta_ms": firing_delta(baseline["first_firing_offset_ms"], candidate["first_firing_offset_ms"]),
        })
        if max_delay is not None:
            gate_groups.append(timeline_delay_result(number, before_offsets, after_offsets, max_delay))
        # A quiet-only incident has no positive checkpoint by design.
        if timeline.quiet_through is not None:
            quiet_results.append(timeline_quiet_result(number, before_offsets, after_offsets, timeline.quiet_through))
        if number in timeline.deadline_groups:
            if timeline.fire_by is not None:
                deadline_results.append(timeline_deadline_result(number, after_offsets, timeline.fire_by))
            if timeline.resolve_by is not None:
                resolution_results.append(timeline_resolution_result(
                    number, before_offsets, after_offsets, evaluation, timeline.end, timeline.resolve_by,
                ))
            if timeline.max_refires is not None:
                # Display may start mid-incident. The limit covers every evaluation tick from zero.
                before_runs = firing_intervals(before_offsets, evaluation) if start else baseline["firing_intervals"]
                after_runs = firing_intervals(after_offsets, evaluation) if start else candidate["firing_intervals"]
                refire_results.append(timeline_refire_result(number, before_runs, after_runs, timeline.max_refires))
    report = {
        "schema_version": 1,
        "fixture_path": str(timeline.fixture.path),
        "alertname": timeline.alertname,
        **({"match_labels": timeline.match_labels} if timeline.match_labels is not None else {}),
        "evaluation_interval_ms": evaluation,
        "start_offset_ms": start,
        "end_offset_ms": timeline.end,
        "groups": groups,
    }
    if max_delay is not None:
        checked = sum(group["status"] != "no_baseline" for group in gate_groups)
        report["gate"] = {
            "mode": "max-delay",
            "max_delay_ms": max_delay,
            "passed": checked > 0 and all(group["status"] in ("passed", "no_baseline") for group in gate_groups),
            "checked_groups": checked,
            "groups": gate_groups,
        }
    # The delay check above can skip groups without a baseline. The other
    # checks require every selected group to pass.
    checks = (
        ("deadline_gate", "fire_by_ms", timeline.fire_by, deadline_results),
        ("resolution_gate", "resolve_by_ms", timeline.resolve_by, resolution_results),
        ("refire_gate", "max_refires", timeline.max_refires, refire_results),
        ("quiet_gate", "quiet_through_ms", timeline.quiet_through, quiet_results),
        ("instance_gate", "max_firing_instances", timeline.max_firing_instances, instance_results),
        ("distinct_instance_gate", "max_distinct_instances", timeline.max_distinct_instances, distinct_results),
    )
    for key, field, limit, results in checks:
        if limit is not None:
            report[key] = {
                "mode": field.removesuffix("_ms").replace("_", "-"),
                field: limit,
                "passed": all(group["status"] == "passed" for group in results),
                "checked_groups": len(results),
                "groups": results,
            }
    if any(key in report for key, *_ in checks):
        report["passed"] = timeline_passed(report)
    return report


def timeline_passed(report):
    return all(report[key]["passed"] for key in TIMELINE_GATE_KEYS if key in report)


def add_timeline_provenance(report, fixture, revisions, rule_paths, fixture_commit, *, bundle=None):
    if bundle is not None:
        report["bundle"] = bundle
        if "before" in rule_paths:
            report["baseline_source"] = "rules"
        else:
            report["baseline_source"] = "bundle"
            rule_paths = {"before": bundle["rule_files"], "after": rule_paths["after"]}
        if revisions is not None:
            fixture_commit = revisions[0]
    if revisions is not None:
        before_commit, after_commit = revisions
        report["commits"] = {"before": before_commit, "after": after_commit}
    if rule_paths is not None:
        report["rule_files"] = rule_paths
    if fixture_commit is not None:
        report["fixture_commit"] = fixture_commit
    if fixture.sha256 is not None:
        report["fixture_sha256"] = fixture.sha256
    if fixture.capture_summary is not None:
        report["capture_summary"] = str(fixture.capture_summary)


def format_observed_offset(offset):
    return as_duration(offset) if offset is not None else "—"


def format_timeline_shift(delta):
    if delta is None:
        return "—"
    if delta == 0:
        return "0s"
    return f"{as_duration(abs(delta))} {'earlier' if delta < 0 else 'later'}"


def print_timeline_gate(gate, end):
    limit = as_duration(gate["max_delay_ms"])
    verdict = "Passed" if gate["passed"] else "Failed"
    print(f"\nTiming gate `max-delay {limit}` **{verdict}**. Measured from 0s through {end}.\n")
    if not gate["checked_groups"]:
        print("No baseline firing was observed in any selected group.\n")
    statuses = {
        "passed": "Within limit",
        "delayed": "Delay exceeds limit",
        "missing_after": "No candidate firing through end",
        "no_baseline": "No baseline firing observed",
    }
    print("| Group | Baseline first firing | Candidate first firing | Shift | Gate result |")
    print("| ---: | --- | --- | --- | --- |")
    for group in gate["groups"]:
        cells = [
            str(group["group"]), format_observed_offset(group["before_first_firing_offset_ms"]),
            format_observed_offset(group["after_first_firing_offset_ms"]),
            format_timeline_shift(group["first_firing_delta_ms"]), statuses[group["status"]],
        ]
        print("| " + " | ".join(cells) + " |")


def print_deadline_gate(gate, end):
    limit = as_duration(gate["fire_by_ms"])
    verdict = "Passed" if gate["passed"] else "Failed"
    print(f"\nTiming gate `fire-by {limit}` **{verdict}**. Measured from 0s through {end}.\n")
    statuses = {
        "passed": "Fired by deadline",
        "late": "Fired after deadline",
        "missing_after": "No candidate firing through end",
    }
    print("| Group | Candidate first firing | Gate result |")
    print("| ---: | --- | --- |")
    for group in gate["groups"]:
        offset = format_observed_offset(group["after_first_firing_offset_ms"])
        print(f"| {group['group']} | {offset} | {statuses[group['status']]} |")


def resolution_result(group):
    if group["status"] == "missing_after":
        return "No candidate firing observed"
    if group["status"] == "still_firing":
        return "Still firing at end"
    resolved = as_duration(group["after_resolved_offset_ms"])
    verdict = "Passed" if group["status"] == "passed" else "Late"
    return f"Resolved at {resolved} ({verdict})"


def print_resolution_gate(gate, end):
    limit = as_duration(gate["resolve_by_ms"])
    verdict = "Passed" if gate["passed"] else "Failed"
    print(f"\nTiming gate `resolve-by {limit}` **{verdict}**. Measured from 0s through {end}.\n")
    print("Final resolution is the first quiet evaluation after the last observed firing.\n")
    print("| Group | Baseline last firing | Baseline final resolution | Candidate last firing | Candidate final resolution |")
    print("| ---: | --- | --- | --- | --- |")
    for group in gate["groups"]:
        baseline_last = format_observed_offset(group["before_last_firing_offset_ms"])
        baseline_resolution = format_observed_offset(group["before_resolved_offset_ms"])
        candidate_last = format_observed_offset(group["after_last_firing_offset_ms"])
        print(f"| {group['group']} | {baseline_last} | {baseline_resolution} | {candidate_last} "
              f"| {resolution_result(group)} |")


def format_refire_count(count):
    return str(count) if count is not None else "No firing observed"


def refire_result(group):
    if group["status"] == "too_many_refires":
        excess = as_duration(group["first_excess_refire_offset_ms"])
        return f"Too many refires (first excess refire at {excess})"
    if group["status"] == "missing_after":
        return "No candidate firing observed"
    return "Passed"


def print_refire_gate(gate, end):
    verdict = "Passed" if gate["passed"] else "Failed"
    print(f"\nTiming gate `max-refires {gate['max_refires']}` **{verdict}**. Measured from 0s through {end}.\n")
    print("A refire starts when the alert fires again after a quiet evaluation. "
          "The gate checks groups with an expected firing checkpoint.\n")
    print("| Group | Baseline refires | Candidate refires | Gate result |")
    print("| ---: | --- | --- | --- |")
    for group in gate["groups"]:
        before = format_refire_count(group["before_refires"])
        after = format_refire_count(group["after_refires"])
        print(f"| {group['group']} | {before} | {after} | {refire_result(group)} |")


def quiet_result(group, side="after"):
    count = group[f"{side}_firing_ticks"]
    if not count:
        return "Stayed quiet"
    first = as_duration(group[f"{side}_first_firing_offset_ms"])
    return f"First fired at {first} ({count} firing tick{'s' if count != 1 else ''})"


def print_quiet_gate(gate):
    verdict = "Passed" if gate["passed"] else "Failed"
    limit = as_duration(gate["quiet_through_ms"])
    print(f"\nTiming gate `quiet-through {limit}` **{verdict}**. Measured from 0s through {limit}.\n")
    print("| Group | Before | After | Gate result |")
    print("| ---: | --- | --- | --- |")
    for group in gate["groups"]:
        result = "Passed" if group["status"] == "passed" else "Unexpected firing"
        print(f"| {group['group']} | {quiet_result(group, 'before')} | {quiet_result(group)} | {result} |")


def format_instance_peak(row, side="after"):
    count = row[f"{side}_peak"]
    offset = row[f"{side}_peak_offset_ms"]
    return f"{count} at {as_duration(offset)}" if offset is not None else "0"


def format_first_excess(row):
    if row["first_excess_offset_ms"] is None:
        return "—"
    return f"{row['first_excess_count']} at {as_duration(row['first_excess_offset_ms'])}"


def print_instance_gate(gate, end):
    verdict = "Passed" if gate["passed"] else "Failed"
    limit = gate["max_firing_instances"]
    print(f"\nTiming gate `max-firing-instances {limit}` **{verdict}**. "
          f"Counted distinct firing label sets at each evaluation from 0s through {end}.\n")
    print("| Group | Before peak | After peak | First over limit | Ticks over limit | Result |")
    print("| ---: | --- | --- | --- | ---: | --- |")
    for row in gate["groups"]:
        first = format_first_excess(row)
        result = "Passed" if row["status"] == "passed" else "Too many firing instances"
        print(f"| {row['group']} | {format_instance_peak(row, 'before')} | {format_instance_peak(row)} "
              f"| {first} | {row['excess_ticks']} | {result} |")


def format_varying_labels(names):
    def display(name):
        return name if name.isprintable() and name == name.strip() else json.dumps(name)

    return ", ".join(markdown_code(display(name)) for name in names) or "—"


def print_distinct_instance_gate(gate, end):
    verdict = "Passed" if gate["passed"] else "Failed"
    limit = gate["max_distinct_instances"]
    print(f"\nTiming gate `max-distinct-instances {limit}` **{verdict}**. "
          f"Counted each firing label set once per group from 0s through {end}, even if it returned.\n")
    print("| Group | Before distinct | After distinct | First over limit | Varying labels before | Varying labels after | Result |")
    print("| ---: | ---: | ---: | --- | --- | --- | --- |")
    for row in gate["groups"]:
        result = "Passed" if row["status"] == "passed" else "Too many distinct instances"
        print(f"| {row['group']} | {row['before_distinct']} | {row['after_distinct']} | {format_first_excess(row)} "
              f"| {format_varying_labels(row['before_varying_labels'])} "
              f"| {format_varying_labels(row['after_varying_labels'])} | {result} |")


def print_timeline_report(report, *, heading="##"):
    print(f"{heading} Prometheus alert firing timeline\n")
    print(f"{markdown_code(timeline_alert_label(report))} in {markdown_code(report['fixture_path'])}.\n")
    commits = report.get("commits")
    if rule_paths := report.get("rule_files"):
        for side in ("before", "after"):
            paths = ", ".join(markdown_code(path) for path in rule_paths[side])
            if side == "before" and report.get("baseline_source") == "bundle":
                location = f" in bundle {markdown_code(report['bundle']['path'])}"
            else:
                location = f" from Git commit `{commits[side]}`" if commits else ""
            print(f"{side.title()} rules{location} ({paths}).\n")
    if fixture_commit := report.get("fixture_commit"):
        print(f"Loaded the fixture from Git commit `{fixture_commit}`.\n")
    if checksum := report.get("fixture_sha256"):
        if summary := report.get("capture_summary"):
            print(f"Verified fixture SHA-256 `{checksum}` against {markdown_code(summary)}.\n")
        else:
            print(f"Fixture SHA-256 `{checksum}`.\n")
    start = as_duration(report["start_offset_ms"])
    end = as_duration(report["end_offset_ms"])
    step = as_duration(report["evaluation_interval_ms"])
    print(f"Observed every {step} from {start} through {end}, relative to each test group start.\n")
    print("| Group | Before first observed firing | After first observed firing | Shift | Before firing intervals | After firing intervals |")
    print("| ---: | --- | --- | --- | --- | --- |")
    for group in report["groups"]:
        first_firings, periods = [], []
        for side in ("before", "after"):
            timeline = group[side]
            first_firings.append(format_observed_offset(timeline["first_firing_offset_ms"]))
            intervals = []
            for interval in timeline["firing_intervals"]:
                first_tick, last_tick = interval["start_offset_ms"], interval["end_offset_ms"]
                first_label = as_duration(first_tick)
                intervals.append(first_label if first_tick == last_tick else f"{first_label}–{as_duration(last_tick)}")
            periods.append(", ".join(intervals) or "—")
        shift = format_timeline_shift(group["first_firing_delta_ms"])
        cells = [str(group["group"]), *first_firings, shift, *periods]
        print("| " + " | ".join(cells) + " |")
    if "gate" in report:
        print_timeline_gate(report["gate"], end)
    if "deadline_gate" in report:
        print_deadline_gate(report["deadline_gate"], end)
    if "resolution_gate" in report:
        print_resolution_gate(report["resolution_gate"], end)
    if "refire_gate" in report:
        print_refire_gate(report["refire_gate"], end)
    if "quiet_gate" in report:
        print_quiet_gate(report["quiet_gate"])
    if "instance_gate" in report:
        print_instance_gate(report["instance_gate"], end)
    if "distinct_instance_gate" in report:
        print_distinct_instance_gate(report["distinct_instance_gate"], end)


def print_timeline_policy(policy):
    checks = policy["checks"]
    passed = sum(timeline_passed(check) for check in checks)
    verdict = "Passed" if policy["passed"] else "Failed"
    print(f"\n## Alert firing delay policy\n\n**{verdict}** ({passed}/{len(checks)} checks) "
          f"for {markdown_code(policy['path'])}.\n")
    if commit := policy.get("commit"):
        print(f"Loaded the policy from Git commit `{commit}`.\n")
    print(f"Policy SHA-256 `{policy['sha256']}`.")
    for check in checks:
        print()
        print_timeline_report(check, heading="###")


def nonnegative_count(value):
    if not value.isascii() or not value.isdecimal():
        raise argparse.ArgumentTypeError("expected a nonnegative integer written with ASCII digits")
    return int(value)


def timeline_main(argv):
    parser = argparse.ArgumentParser(
        prog=f"{Path(sys.argv[0]).name} timeline",
        description="Compare firing offsets and intervals from the same incident fixture.",
    )
    parser.add_argument("fixture", type=Path, help="test fixture generated by this CLI")
    add_rule_comparison_options(parser)
    parser.add_argument(
        "--capture-summary", type=Path, action="append",
        help="verify the fixture hash against this capture summary",
    )
    parser.add_argument("--alertname", required=True, help="alert name from the fixture's checkpoints")
    parser.add_argument("--match-label", action="append", metavar="NAME=VALUE",
                        help="require this exact final alert label at a firing tick (repeat for multiple labels)")
    parser.add_argument("--start", default="0s", metavar="DURATION", help="first offset to observe (default: 0s)")
    parser.add_argument("--end", required=True, metavar="DURATION", help="last offset to observe (inclusive)")
    parser.add_argument("--max-delay", metavar="DURATION", help="gate the first proposed firing against the baseline from 0s")
    parser.add_argument("--fire-by", metavar="DURATION", help="latest allowed first proposed firing from the test group start")
    parser.add_argument("--quiet-through", metavar="DURATION",
                        help="require no proposed firing from 0s through this offset, including both endpoints")
    parser.add_argument("--resolve-by", metavar="DURATION",
                        help="require the proposed alert to fire, then clear by this offset and stay clear through the end")
    parser.add_argument("--max-refires", metavar="N", type=nonnegative_count,
                        help="maximum times the proposed alert may fire again after clearing, per test group from 0s")
    parser.add_argument("--max-firing-instances", metavar="N", type=nonnegative_count,
                        help="maximum distinct alert label sets firing at any one tick per test group from 0s")
    parser.add_argument("--max-distinct-instances", metavar="N", type=nonnegative_count,
                        help="maximum distinct firing label sets across all ticks per test group from 0s")
    parser.add_argument("--promtool", default="promtool", help="promtool executable or path")
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown", help="report format (default: markdown)")
    args = parser.parse_args(argv)
    if not args.alertname.strip():
        parser.error("--alertname must not be empty")
    if args.capture_summary is not None and len(args.capture_summary) != 1:
        parser.error("provide only one --capture-summary for the timeline fixture")
    try:
        sources = load_comparison_rules(parser, args)
        fixture, = load_replay_fixtures([args.fixture], args.capture_summary, sources.repo, sources.fixture_commit)
        start, end = duration_ms(args.start), duration_ms(args.end)
        max_delay = duration_ms(args.max_delay) if args.max_delay is not None else None
        fire_by = duration_ms(args.fire_by) if args.fire_by is not None else None
        resolve_by = duration_ms(args.resolve_by) if args.resolve_by is not None else None
        timeline = prepare_timeline(
            fixture, args.alertname, start, end, max_delay,
            fire_by=fire_by, resolve_by=resolve_by, max_refires=args.max_refires,
            match_labels=parse_match_labels(args.match_label),
            quiet_through=duration_ms(args.quiet_through) if args.quiet_through is not None else None,
            max_firing_instances=args.max_firing_instances,
            max_distinct_instances=args.max_distinct_instances,
        )
        before_rules = comparison_rule_bytes(sources.before, args.rule_format)
        after_rules = comparison_rule_bytes(sources.after, args.rule_format)
        promtool = require_promtool(args.promtool)
        with TemporaryDirectory() as temporary:
            path = Path(temporary)
            before, = test_rule_version(promtool, [timeline.probes], [before_rules], path / "before")
            after, = test_rule_version(promtool, [timeline.probes], [after_rules], path / "after")
        report = build_timeline_report(timeline, before, after)
        add_timeline_provenance(report, fixture, sources.revisions, sources.rule_paths, sources.fixture_commit)
    except (OSError, ValueError, TypeError) as exc:
        parser.exit(2, f"error: {exc}\n")
    if args.format == "json":
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print_timeline_report(report)
    return int(not timeline_passed(report))


def add_comparison_timeline_options(parser, source, *, path_type):
    parser.add_argument("--timeline-policy", type=Path, help="JSON file with one or more alert firing or recovery checks")
    parser.add_argument("--timeline-alertname", help="alert to check for firing or recovery")
    parser.add_argument("--timeline-match-label", action="append", metavar="NAME=VALUE",
                        help="select a timeline by exact final alert label (repeat for multiple labels)")
    parser.add_argument("--timeline-end", metavar="DURATION", help="last offset to observe for timing checks")
    parser.add_argument("--timeline-max-delay", metavar="DURATION", help="maximum allowed first-firing delay")
    parser.add_argument("--timeline-fire-by", metavar="DURATION", help="latest allowed first proposed firing from the test group start")
    parser.add_argument("--timeline-quiet-through", metavar="DURATION",
                        help="require no proposed firing from 0s through this offset, including both endpoints")
    parser.add_argument("--timeline-resolve-by", metavar="DURATION",
                        help="require the proposed alert to fire, then clear by this offset and stay clear through the end")
    parser.add_argument("--timeline-max-refires", metavar="N", type=nonnegative_count,
                        help="maximum times the proposed alert may fire again after clearing, per test group from 0s")
    parser.add_argument("--timeline-max-firing-instances", metavar="N", type=nonnegative_count,
                        help="maximum distinct alert label sets firing at any one tick per test group from 0s")
    parser.add_argument("--timeline-max-distinct-instances", metavar="N", type=nonnegative_count,
                        help="maximum distinct firing label sets across all ticks per test group from 0s")
    parser.add_argument(
        f"--timeline-{source}", type=path_type,
        help=f"one of the listed {source}s (required for timing with multiple {source}s)",
    )


def comparison_timeline_index(parser, args, paths, selection, source):
    limits = (args.timeline_max_delay, args.timeline_fire_by, args.timeline_resolve_by, args.timeline_max_refires,
              args.timeline_quiet_through, args.timeline_max_firing_instances, args.timeline_max_distinct_instances)
    options = (args.timeline_alertname, args.timeline_end, args.timeline_match_label, *limits)
    if args.timeline_policy is not None and (any(option is not None for option in options) or selection is not None):
        parser.error("--timeline-policy cannot be combined with individual timeline options")
    if all(option is None for option in options) and selection is None:
        return None
    if args.timeline_alertname is None or args.timeline_end is None or all(limit is None for limit in limits):
        parser.error("--timeline-alertname and --timeline-end are required together with "
                     "--timeline-max-delay or --timeline-fire-by or --timeline-resolve-by or --timeline-max-refires "
                     "or --timeline-quiet-through or --timeline-max-firing-instances or --timeline-max-distinct-instances")
    if not args.timeline_alertname.strip():
        parser.error("--timeline-alertname must not be empty")
    if selection is None:
        if len(paths) != 1:
            parser.error(f"--timeline-{source} is required when comparing multiple {source}s")
        return 0
    if selection not in paths:
        parser.error(f"--timeline-{source} must match one of the supplied incident {source}s")
    return paths.index(selection)


def read_checks_policy_source(path, repo, commit, label, *, inventory=None, collect_unreadable=False, read_archive=None):
    contents, checksum = read_replay_source(
        path, repo, commit, label, checksum=True, inventory=inventory,
        collect_unreadable=collect_unreadable, read_archive=read_archive,
    )
    if contents is None:
        return None
    origin = {"path": str(path), "sha256": checksum}
    if commit is not None:
        origin["commit"] = commit
    return contents, origin


def load_checks_policy(path, repo, commit, label, *, source=None):
    contents, origin = source if source is not None else read_checks_policy_source(path, repo, commit, label)
    try:
        document = json.loads(contents.decode("utf-8"), object_pairs_hook=unique_json_object)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"{path}: invalid {label} JSON: {exc}") from exc
    version = document.get("schema_version") if isinstance(document, dict) else None
    if type(version) is not int or version != 1:
        raise ValueError(f"{path}: {label} requires schema_version 1")
    if document.keys() - {"schema_version", "checks"}:
        raise ValueError(f"{path}: {label} contains unknown fields")
    checks = document.get("checks")
    if not isinstance(checks, list) or not checks:
        raise ValueError(f"{path}: {label} requires a nonempty checks array")
    return checks, origin


def prepare_bundle_coverage_policies(path, bundles, repo, commit, *, shared_policy=None):
    if path is None:
        return dict.fromkeys(bundles, shared_policy), None
    checks, origin = load_checks_policy(path, repo, commit, "bundle coverage policy")
    sources = set(bundles)
    policies = {}
    criteria = {"max_gap", "required_metrics"}
    for number, check in enumerate(checks, start=1):
        try:
            if not isinstance(check, dict) or not criteria.intersection(check):
                raise ValueError("requires at least one of max_gap or required_metrics")
            if check.keys() - criteria - {"source"}:
                raise ValueError("contains unknown fields")
            if "source" in check:
                source = check["source"]
                if not isinstance(source, str) or not source.strip():
                    raise ValueError("source must be a nonempty path")
                if source not in sources:
                    raise ValueError(f"source {source!r} must match one of the supplied bundle paths")
            elif len(bundles) == 1:
                source = bundles[0]
            else:
                raise ValueError("source is required for multiple bundles")
            if source in policies:
                raise ValueError(f"duplicate check for bundle {source!r}")
            max_gap = check.get("max_gap")
            if "max_gap" in check and not isinstance(max_gap, str):
                raise ValueError("max_gap must be a positive duration string")
            metrics = check.get("required_metrics")
            if "required_metrics" in check and (
                not isinstance(metrics, list) or not metrics or any(not isinstance(name, str) for name in metrics)
            ):
                raise ValueError("required_metrics must be a nonempty array of metric names")
            policies[source] = parse_coverage_policy(max_gap, metrics, bundle=True)
        except ValueError as exc:
            raise ValueError(f"{path}: check {number}: {exc}") from exc
    missing = [repr(source) for source in bundles if source not in policies]
    if missing:
        raise ValueError(f"{path}: missing checks for bundles {', '.join(missing)}")
    return policies, origin


def prepare_policy_timelines(path, fixtures, paths, repo, commit, *, policy_source=None):
    checks, origin = load_checks_policy(path, repo, commit, "timeline policy", source=policy_source)
    positions = {source: index for index, source in enumerate(paths)}
    required = {"alertname", "end"}
    limits = {"max_delay", "fire_by", "resolve_by", "max_refires", "quiet_through", "max_firing_instances",
              "max_distinct_instances"}
    allowed = required | limits | {"source", "match_labels"}
    seen = set()
    timelines = []
    remaining_ticks = MAX_TIMELINE_TICKS
    for number, check in enumerate(checks, start=1):
        try:
            if not isinstance(check, dict) or not required <= check.keys() or not limits.intersection(check):
                raise ValueError("requires alertname, end, and at least one of max_delay or fire_by or resolve_by "
                                 "or max_refires or quiet_through or max_firing_instances or max_distinct_instances")
            if check.keys() - allowed:
                raise ValueError("contains unknown fields")
            alertname = check["alertname"]
            if not isinstance(alertname, str) or not alertname.strip():
                raise ValueError("alertname must be a nonempty string")
            if "source" in check:
                source = check["source"]
                if not isinstance(source, str) or not source.strip():
                    raise ValueError("source must be a nonempty path")
                key = Path(source) if isinstance(paths[0], Path) else source
                if key not in positions:
                    raise ValueError(f"source {source!r} must match one of the supplied incident paths")
                index = positions[key]
            elif len(paths) != 1:
                raise ValueError("source is required when comparing multiple incidents")
            else:
                index = 0
            match_labels = validate_match_labels(check["match_labels"]) if "match_labels" in check else None
            identity = (index, alertname, tuple(match_labels.items()) if match_labels else ())
            if identity in seen:
                raise ValueError(f"duplicate check for {alertname!r} in {paths[index]}")
            end = duration_ms(check["end"])
            max_delay = duration_ms(check["max_delay"]) if "max_delay" in check else None
            fire_by = duration_ms(check["fire_by"]) if "fire_by" in check else None
            resolve_by = duration_ms(check["resolve_by"]) if "resolve_by" in check else None
            for field in ("max_refires", "max_firing_instances", "max_distinct_instances"):
                if field in check and (type(check[field]) is not int or check[field] < 0):
                    raise ValueError(f"{field} must be a nonnegative integer")
            timeline = prepare_timeline(
                fixtures[index], alertname, 0, end, max_delay,
                fire_by=fire_by, resolve_by=resolve_by, max_refires=check.get("max_refires"), tick_budget=remaining_ticks,
                max_firing_instances=check.get("max_firing_instances"),
                max_distinct_instances=check.get("max_distinct_instances"),
                match_labels=match_labels,
                quiet_through=duration_ms(check["quiet_through"]) if "quiet_through" in check else None,
            )
        except ValueError as exc:
            raise ValueError(f"{path}: check {number}: {exc}") from exc
        seen.add(identity)
        timelines.append((index, timeline))
        remaining_ticks -= timeline.evaluation_ticks
    return timelines, origin


def prepare_comparison_timelines(args, fixtures, index, paths, *, repo=None, commit=None, policy_source=None):
    if args.timeline_policy is not None:
        return prepare_policy_timelines(args.timeline_policy, fixtures, paths, repo, commit, policy_source=policy_source)
    if index is None:
        return (), None
    max_delay = duration_ms(args.timeline_max_delay) if args.timeline_max_delay is not None else None
    fire_by = duration_ms(args.timeline_fire_by) if args.timeline_fire_by is not None else None
    resolve_by = duration_ms(args.timeline_resolve_by) if args.timeline_resolve_by is not None else None
    timeline = prepare_timeline(
        fixtures[index], args.timeline_alertname, 0, duration_ms(args.timeline_end), max_delay,
        fire_by=fire_by, resolve_by=resolve_by, max_refires=args.timeline_max_refires,
        match_labels=parse_match_labels(args.timeline_match_label),
        max_firing_instances=args.timeline_max_firing_instances,
        max_distinct_instances=args.timeline_max_distinct_instances,
        quiet_through=duration_ms(args.timeline_quiet_through) if args.timeline_quiet_through is not None else None,
    )
    return ((index, timeline),), None


def load_fixture_inputs_manifest(path):
    from fixture_inputs import read_input_manifest

    try:
        if str(path) == "-":
            return read_input_manifest(sys.stdin.buffer)
        with Path(path).open("rb") as source:
            return read_input_manifest(source)
    except (OSError, ValueError) as exc:
        raise ValueError(f"fixture input manifest {str(path)!r}: {exc}") from exc


def comparison_input_archive(args):
    if args.fixture_inputs_archive is None:
        return nullcontext()
    from fixture_archive import open_input_archive

    layout = []
    for index, path in enumerate(args.fixtures):
        layout.append(("fixture", path))
        if args.capture_summary is not None:
            layout.append(("capture_summary", args.capture_summary[index]))
    if args.timeline_policy is not None:
        layout.append(("timeline_policy", args.timeline_policy))
    return open_input_archive(args.fixture_inputs_archive, layout)


def add_working_input_options(parser):
    parser.add_argument(
        "--fixture-inputs-sha256", metavar="record|HEX",
        help="record or verify the SHA-256 of working fixtures, capture summaries and timeline policy in input order",
    )
    parser.add_argument(
        "--fixture-inputs-manifest", metavar="REVIEW.json|-",
        help="check working inputs against a recorded comparison report or read it from standard input (-)",
    )
    parser.add_argument(
        "--fixture-inputs-archive", type=Path, metavar="ZIP",
        help="read fixtures, capture summaries and the timing policy by their recorded names from a pack-inputs archive",
    )
    parser.add_argument(
        "--capture-summary", type=Path, action="append",
        help="verify the fixture hash against this capture summary (one per fixture, in the same order)",
    )


def validate_working_input_options(parser, args, fixture_ref=None):
    expected = args.fixture_inputs_sha256
    manifest = args.fixture_inputs_manifest
    if args.fixture_inputs_archive is not None and fixture_ref is not None:
        parser.error("--fixture-inputs-archive cannot be used with --fixture-ref")
    if manifest is not None:
        if fixture_ref is not None:
            parser.error("--fixture-inputs-manifest cannot be used with --fixture-ref")
        if expected == "record":
            parser.error("--fixture-inputs-manifest cannot be used with --fixture-inputs-sha256=record")
    if expected is not None:
        if fixture_ref is not None:
            parser.error("--fixture-inputs-sha256 cannot be used with --fixture-ref")
        if expected != "record" and not SHA256_HEX.fullmatch(expected):
            parser.error("--fixture-inputs-sha256 must be 'record' or a 64-digit hexadecimal SHA-256")
    if args.capture_summary is not None and len(args.capture_summary) != len(args.fixtures):
        parser.error("provide one --capture-summary per incident fixture, in the same order")


def comparison_input_expectation(args):
    expected = args.fixture_inputs_sha256
    if args.fixture_inputs_manifest is None:
        return expected, None
    inventory = load_fixture_inputs_manifest(args.fixture_inputs_manifest)
    recorded_digest = inventory.sha256()
    if expected is not None and expected.lower() != recorded_digest:
        raise ValueError(f"--fixture-inputs-sha256 {expected} differs from the manifest SHA-256 {recorded_digest}")
    return recorded_digest, inventory


def load_comparison_inputs(args, timing_index, repo=None, fixture_commit=None, *, expectation=None):
    expected, expected_inputs = comparison_input_expectation(args) if expectation is None else expectation
    inventory = None
    if expected is not None or args.fixture_inputs_archive is not None:
        from fixture_inputs import InputInventory, describe_drift

        inventory = InputInventory()
    validation_errors = [] if expected not in (None, "record") else None
    with comparison_input_archive(args) as read_archive:
        collect_unreadable = expected_inputs is not None and read_archive is None
        fixtures = load_replay_fixtures(
            args.fixtures, args.capture_summary, repo, fixture_commit, inventory=inventory,
            collect_unreadable=collect_unreadable, validation_errors=validation_errors, read_archive=read_archive,
        )
        policy_source = None
        if inventory is not None and args.timeline_policy is not None:
            policy_source = read_checks_policy_source(
                args.timeline_policy, repo, None, "timeline policy", inventory=inventory,
                collect_unreadable=collect_unreadable, read_archive=read_archive,
            )
    if expected_inputs is not None:
        if drift := describe_drift(expected_inputs, inventory):
            raise ValueError(drift)
    elif expected not in (None, "record"):
        actual = inventory.sha256()
        if expected.lower() != actual:
            raise ValueError(
                f"fixture inputs SHA-256 mismatch: expected {expected}, actual {actual}. "
                "Restore the original fixtures, capture summaries and timeline policy in the same input order."
            )
    if validation_errors:
        raise validation_errors[0]
    timelines, policy = prepare_comparison_timelines(
        args, fixtures, timing_index, args.fixtures, repo=repo, commit=fixture_commit, policy_source=policy_source,
    )
    return fixtures, timelines, policy, inventory


def compare_main(argv):
    parser = argparse.ArgumentParser(
        prog=f"{Path(sys.argv[0]).name} compare",
        description="Compare two rulesets against identical captured samples and alert expectations.",
    )
    parser.add_argument("fixtures", metavar="fixture", type=Path, nargs="+", help="test fixtures generated by this CLI")
    add_rule_comparison_options(parser)
    add_working_input_options(parser)
    add_comparison_timeline_options(parser, "fixture", path_type=Path)
    add_comparison_report_options(parser)
    args = parser.parse_args(argv)
    validate_working_input_options(parser, args, args.fixture_ref)
    timing_index = comparison_timeline_index(parser, args, args.fixtures, args.timeline_fixture, "fixture")
    try:
        expectation = comparison_input_expectation(args)
        sources = load_comparison_rules(parser, args)
        fixtures, timelines, policy, inventory = load_comparison_inputs(
            args, timing_index, sources.repo, sources.fixture_commit, expectation=expectation,
        )
        before_rules = comparison_rule_bytes(sources.before, args.rule_format)
        after_rules = comparison_rule_bytes(sources.after, args.rule_format)
        return compare(
            fixtures, [before_rules] * len(fixtures), after_rules, args.promtool, revisions=sources.revisions,
            gate=args.gate, json_report=args.json_report, fixture_commit=sources.fixture_commit,
            junit_report=args.junit_report, rule_paths=sources.rule_paths,
            show_rule_paths=args.before_rule_file is not None, timelines=timelines, timeline_policy=policy,
            fixture_inputs=inventory, alert_coverage_mode=args.alert_coverage,
        )
    except (OSError, ValueError, TypeError) as exc:
        parser.exit(2, f"error: {exc}\n")


def compare_bundle_main(argv):
    parser = argparse.ArgumentParser(
        prog=f"{Path(sys.argv[0]).name} compare-bundle",
        description="Use incident bundles to compare proposed rules with archived or explicitly supplied baseline rules.",
    )
    parser.add_argument("bundles", metavar="bundle", nargs="+", help="ZIP archives created with bundle (repository-root-relative in Git mode)")
    parser.add_argument("--before", type=Path, action="append", help="override the archived baseline with a local rule file (repeatable)")
    parser.add_argument("--after", type=Path, action="append", help="proposed rule file in the working tree (repeatable)")
    parser.add_argument("--bundle-ref", help="Git ref or commit containing the bundles, policies, and any explicit baseline rules")
    parser.add_argument("--after-ref", help="Git ref or commit containing the proposed rules")
    parser.add_argument("--rule-file", action="append", help="repository-root-relative proposed rule path when using archived baselines (repeatable)")
    parser.add_argument("--before-rule-file", action="append", help="repository-root-relative baseline rule path at --bundle-ref (repeatable)")
    parser.add_argument("--after-rule-file", action="append", help="repository-root-relative proposed rule path at --after-ref with an explicit baseline (repeatable)")
    parser.add_argument("--repo", type=Path, help="Git repository for ref comparison (default: current directory)")
    parser.add_argument("--bundle-coverage-policy", type=Path, help="JSON file with sample coverage checks for each bundle")
    parser.add_argument("--bundle-max-gap", metavar="DURATION", help="check gaps against a positive duration using each bundle's raw capture")
    parser.add_argument(
        "--bundle-require-metric", dest="required_metrics", metavar="NAME", action="append",
        help="require a raw sample of this exact metric in each bundle (repeatable, accepts a JSON-quoted name)",
    )
    parser.add_argument(
        "--rule-format", choices=("prometheus", "kubernetes"), default="prometheus",
        help="input format of explicitly supplied rule files (default: prometheus)",
    )
    add_comparison_timeline_options(parser, "bundle", path_type=str)
    add_comparison_report_options(parser)
    args = parser.parse_args(argv)
    scoped_paths = args.before_rule_file is not None or args.after_rule_file is not None
    git_mode = scoped_paths or any(value is not None for value in (args.bundle_ref, args.after_ref, args.rule_file, args.repo))
    if git_mode and (args.before or args.after):
        parser.error("choose either local rule files or Git ref comparison options")
    if git_mode and not (args.bundle_ref and args.after_ref):
        parser.error("Git bundle comparison requires --bundle-ref and --after-ref")
    if scoped_paths and args.rule_file:
        parser.error("choose either --rule-file or the --before-rule-file and --after-rule-file lists")
    if scoped_paths and not (args.before_rule_file and args.after_rule_file):
        parser.error("provide both --before-rule-file and --after-rule-file lists")
    if git_mode and not (scoped_paths or args.rule_file):
        parser.error("Git bundle comparison requires --rule-file or both --before-rule-file and --after-rule-file lists")
    if not git_mode and not args.after:
        parser.error("file bundle comparison requires at least one --after rule file")
    if args.bundle_coverage_policy is not None and (args.bundle_max_gap is not None or args.required_metrics is not None):
        parser.error("--bundle-coverage-policy cannot be combined with --bundle-max-gap or --bundle-require-metric")
    timing_index = comparison_timeline_index(parser, args, args.bundles, args.timeline_bundle, "bundle")
    try:
        shared_coverage_policy = parse_coverage_policy(args.bundle_max_gap, args.required_metrics, bundle=True)
        identities = args.bundles if git_mode else [os.path.realpath(path, strict=True) for path in args.bundles]
        if len(identities) != len(set(identities)):
            raise ValueError("each incident bundle must be supplied only once")
        repo = (args.repo or Path.cwd()) if git_mode else None
        revisions = (resolve_commit(repo, args.bundle_ref), resolve_commit(repo, args.after_ref)) if git_mode else None
        bundle_commit = revisions[0] if revisions else None
        coverage_policies, coverage_origin = prepare_bundle_coverage_policies(
            args.bundle_coverage_policy, args.bundles, repo, bundle_commit, shared_policy=shared_coverage_policy,
        )
        before = None
        include_archived_rules = not (scoped_paths or args.before)
        with batch_bundle_source(repo, bundle_commit, args.bundles) as copy_bundle:
            replays = [
                load_bundle_replay(
                    path if git_mode else Path(path), repo=repo, commit=bundle_commit, copy_bundle=copy_bundle,
                    include_archived_rules=include_archived_rules, coverage_policy=coverage_policies[path],
                )
                for path in args.bundles
            ]
        if git_mode:
            candidate_paths = args.after_rule_file if scoped_paths else args.rule_file
            after = read_committed_rules(repo, revisions[1], candidate_paths)
            rule_paths = {"after": candidate_paths}
            if scoped_paths:
                before = read_committed_rules(repo, bundle_commit, args.before_rule_file)
                rule_paths = {"before": args.before_rule_file, "after": candidate_paths}
        else:
            after = read_rule_sources(args.after)
            candidate_paths = [str(path) for path in args.after]
            rule_paths = {"after": candidate_paths}
            if args.before:
                before = read_rule_sources(args.before)
                rule_paths = {"before": [str(path) for path in args.before], "after": candidate_paths}
        fixtures, baseline_rule_sets, bundles, coverage_reports = zip(*replays)
        bundle_coverage = None
        if coverage_origin is not None or shared_coverage_policy is not None:
            bundle_coverage = {}
            if coverage_origin is not None:
                bundle_coverage["policy"] = coverage_origin
            else:
                if shared_coverage_policy.max_gap_ms is not None:
                    bundle_coverage["max_gap_ms"] = shared_coverage_policy.max_gap_ms
                if shared_coverage_policy.required_metrics:
                    bundle_coverage["required_metrics"] = list(shared_coverage_policy.required_metrics)
            bundle_coverage["passed"] = all(coverage_passed(report) for report in coverage_reports)
            bundle_coverage["checks"] = [
                {"path": bundle["path"], "coverage": report} for bundle, report in zip(bundles, coverage_reports, strict=True)
            ]
        timelines, policy = prepare_comparison_timelines(
            args, fixtures, timing_index, args.bundles, repo=repo, commit=bundle_commit,
        )
        if before is not None:
            baseline_rule_sets = [comparison_rule_bytes(before, args.rule_format)] * len(fixtures)
        return compare(
            fixtures, baseline_rule_sets, comparison_rule_bytes(after, args.rule_format), args.promtool, revisions=revisions,
            gate=args.gate, json_report=args.json_report, fixture_commit=None, bundles=bundles,
            junit_report=args.junit_report, rule_paths=rule_paths, show_rule_paths=not include_archived_rules,
            timelines=timelines, timeline_policy=policy, bundle_coverage=bundle_coverage,
            alert_coverage_mode=args.alert_coverage,
        )
    except (OSError, ValueError, TypeError) as exc:
        parser.exit(2, f"error: {exc}\n")


def export_rules_main(argv):
    parser = argparse.ArgumentParser(
        prog=f"{Path(sys.argv[0]).name} export-rules",
        description="Export rendered Kubernetes PrometheusRule manifests as native rule files.",
    )
    parser.add_argument("manifests", type=Path, nargs="+", help="rendered manifest files")
    parser.add_argument("--output-dir", required=True, type=Path, help="new directory for native rule files")
    args = parser.parse_args(argv)
    from kubernetes_rules import convert_manifests

    try:
        rules = convert_manifests(read_rule_sources(args.manifests))
        args.output_dir.mkdir()
        created = []
        try:
            for index, content in enumerate(rules, start=1):
                path = args.output_dir / f"rules-{index}.yml"
                with path.open("xb") as output:
                    created.append(path)
                    output.write(content)
        except BaseException:
            for path in created:
                with suppress(OSError):
                    path.unlink()
            with suppress(OSError):
                args.output_dir.rmdir()
            raise
    except (OSError, ValueError, TypeError) as exc:
        parser.exit(2, f"error: {exc}\n")
    print(f"Exported {len(rules)} native rule file(s) to {args.output_dir}.")


def add_required_metric_option(parser):
    parser.add_argument(
        "--require-metric", dest="required_metrics", metavar="NAME", action="append",
        help="require a raw sample of this exact metric in the window (repeatable, accepts a JSON-quoted name)",
    )


def add_capture_source_options(parser):
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--prometheus-url", help="query a Prometheus server for raw historical samples")
    source.add_argument("--matrix", type=Path, action="append", help="read a saved raw query response (repeatable)")
    parser.add_argument("--chunk-window", metavar="DURATION", help="maximum PromQL range per live Prometheus query")
    parser.add_argument("--split-on-limit", action="store_true", help="bisect queries that exceed the Prometheus sample limit")
    parser.add_argument("--max-gap", metavar="DURATION", help="fail on empty captures or gaps exceeding this positive duration")
    add_required_metric_option(parser)
    add_prometheus_connection_options(parser)


def add_prometheus_connection_options(parser):
    parser.add_argument(
        "--bearer-token-file", type=Path, help="read a Prometheus Bearer token from a file instead of PROMETHEUS_BEARER_TOKEN",
    )
    parser.add_argument("--ca-file", type=Path, help="trust this additional PEM CA bundle for a live HTTPS Prometheus URL")
    parser.add_argument("--client-cert-file", type=Path, help="PEM client certificate chain for live HTTPS Prometheus requests")
    parser.add_argument("--client-key-file", type=Path, help="unencrypted PEM private key for --client-cert-file")


def parse_capture_args(parser, argv=None):
    args = parser.parse_args(argv)
    if (args.client_cert_file is None) != (args.client_key_file is None):
        parser.error("--client-cert-file and --client-key-file must be provided together")
    if args.prometheus_url is None:
        if args.bearer_token_file is not None:
            parser.error("--bearer-token-file requires --prometheus-url")
        if args.ca_file is not None:
            parser.error("--ca-file requires --prometheus-url")
        if args.client_cert_file is not None:
            parser.error("--client-cert-file and --client-key-file require --prometheus-url")
        if getattr(args, "chunk_window", None) is not None:
            parser.error("--chunk-window requires --prometheus-url")
        if getattr(args, "split_on_limit", False):
            parser.error("--split-on-limit requires --prometheus-url")
    return args


def add_fixture_generation_options(parser):
    parser.add_argument("--rule-file", type=Path, action="append", help="override config rule_files (repeatable)")
    parser.add_argument("--round-up", action="store_true", help="shift off-grid samples with a numeric sample interval")
    parser.add_argument("--max-shift", metavar="DURATION", help="allow bounded forward shifts if the exact auto grid is too large")


def bundle_main(argv):
    parser = argparse.ArgumentParser(
        prog=f"{Path(sys.argv[0]).name} bundle",
        description="Package raw samples, a replay fixture, native rules, and reports for offline use.",
    )
    parser.add_argument("config", type=Path, help="incident window and expected alert states (JSON)")
    add_capture_source_options(parser)
    add_fixture_generation_options(parser)
    parser.add_argument("--output", required=True, type=Path, help="new ZIP archive")
    args = parse_capture_args(parser, argv)
    try:
        summary = write_bundle(args)
    except FileExistsError:
        parser.exit(1, f"error: output file already exists: {args.output}\n")
    except (ValueError, KeyError, TypeError, AttributeError, InvalidOperation, OSError, OverflowError) as exc:
        parser.exit(1, f"error: {exc}\n")
    print(f"Wrote {args.output} ({summary['series_count']} series, {summary['checkpoint_count']} checkpoints).")


def select_verification_bundles(args, repo, commit):
    if args.bundle_dir is not None:
        base_commit = None
        if args.changed_since is not None:
            base_commit = commit if args.changed_since == args.bundle_ref else resolve_commit(repo, args.changed_since)
        return discover_verification_bundles(repo, commit, args.bundle_dir, base_commit, args.bundle_coverage_policy)

    paths = args.bundles
    identities = paths if commit else [os.path.realpath(path) for path in paths]
    if len(set(identities)) != len(paths):
        raise ValueError("each incident bundle must be supplied only once")
    if commit is None and any(
        path is not None and os.path.realpath(path) in identities for path in (args.json_report, args.junit_report)
    ):
        raise ValueError("report paths must be distinct from input bundle paths")
    return paths, None, None


def replay_result_text(replay):
    result = f"Replay matched {replay['matched']}/{replay['total']} checkpoints."
    if replay["mismatches"]:
        first = replay["mismatches"][0]
        result += (f" First mismatch in group {first['group']} for {first['alertname']!r}"
                   f" at {as_duration(first['offset_ms'])}.")
    return result


def verification_failures(row):
    problems = coverage_failures(row["coverage"]) if "coverage" in row else []
    if "replay" in row and not row["replay"]["passed"]:
        problems.append(replay_result_text(row["replay"]))
    return problems


def verification_status(row):
    coverage_failed = "coverage" in row and not coverage_passed(row["coverage"])
    if "replay" in row and not row["replay"]["passed"]:
        return "coverage_and_replay_failed" if coverage_failed else "replay_failed"
    return "coverage_failed" if coverage_failed else "passed"


def verify_bundle_batch(paths, policies, repo, commit, entries=None, *, promtool=None):
    bundles = []
    summary = {"total": len(paths), "passed": 0, "coverage_failed": 0, "errors": 0}
    if promtool is not None:
        summary.update(replay_failed=0, coverage_and_replay_failed=0)
    with batch_bundle_source(repo, commit, paths, entries) as copy_bundle:
        for path in paths:
            try:
                result = verify_bundle(path, policies[path], repo=repo, commit=commit,
                                       copy_bundle=copy_bundle, promtool=promtool)
            except (OSError, ValueError, TypeError, RecursionError) as exc:
                bundles.append({"bundle_path": path, "status": "error", "error": str(exc)})
                summary["errors"] += 1
                continue
            result.pop("schema_version")
            status = verification_status(result)
            result["status"] = status
            summary[status] += 1
            bundles.append(result)
    report = {"schema_version": 1, "passed": summary["passed"] == len(paths), "summary": summary, "bundles": bundles}
    return report, 2 if summary["errors"] else int(not report["passed"])


def verification_provenance(report, display=str):
    if "bundle_commit" in report:
        yield f"Verified at Git commit `{report['bundle_commit']}`."
    if selection := report.get("selection"):
        directory = markdown_code(display(selection["directory"]))
        yield f"Selected {len(report['bundles'])} of {selection['available']} ZIPs in {directory}."
        if "base_commit" in selection:
            yield f"Compared with Git commit `{selection['base_commit']}`."
        if selection.get("policy_changed"):
            yield "The coverage policy changed. All ZIPs in the directory were selected."
    if policy := report.get("policy"):
        yield f"Coverage policy {markdown_code(display(policy['path']))} (SHA-256 `{policy['sha256']}`)."


VERIFICATION_TABLE = "| Bundle | Verified files | Result | Details |\n| --- | ---: | --- | --- |"


def verification_counts(summary):
    if "replay_failed" in summary:
        return (f"{summary['total']} bundles checked. {summary['passed']} passed, "
                f"{summary['coverage_failed']} failed coverage only, {summary['replay_failed']} failed replay only, "
                f"{summary['coverage_and_replay_failed']} failed both, {summary['errors']} errors.")
    return (f"{summary['total']} bundles checked. {summary['passed']} passed, "
            f"{summary['coverage_failed']} failed coverage, {summary['errors']} errors.")


def verification_table_row(bundle, display=str):
    status = bundle["status"]
    files = len(bundle["verified_files"]) if "verified_files" in bundle else "—"
    if status == "error":
        label, detail = "Error", markdown_code(display(bundle["error"]))
    else:
        label = {
            "passed": "Passed", "coverage_failed": "Coverage failed", "replay_failed": "Replay failed",
            "coverage_and_replay_failed": "Coverage and replay failed",
        }[status]
        details = verification_failures(bundle)
        if "replay" in bundle and bundle["replay"]["passed"]:
            details.append(replay_result_text(bundle["replay"]))
        detail = markdown_text(display(" ".join(details))) if details else "—"
    return f"| {markdown_code(display(bundle['bundle_path']))} | {files} | {label} | {detail} |"


def print_verification_report(report):
    if "bundles" in report:
        print("## Incident bundle verification\n")
    for paragraph in verification_provenance(report):
        print(paragraph, end="\n\n")
    if "bundles" not in report:
        files = report["verified_files"]
        print(f"Verified SHA-256 for {len(files)} files in bundle {markdown_code(report['bundle_path'])}.\n")
        for name in files:
            print(f"- {markdown_code(name)}")
        if "replay" in report:
            print()
            print(markdown_text(replay_result_text(report["replay"])))
        if "coverage" in report:
            print()
            print_coverage_report(report["coverage"])
        return
    print(verification_counts(report["summary"]), end="\n\n")
    if not report["bundles"]:
        print("No ZIPs were added or changed in this directory.")
        return
    print(VERIFICATION_TABLE)
    for bundle in report["bundles"]:
        print(verification_table_row(bundle))


def verify_bundle_main(argv):
    parser = argparse.ArgumentParser(
        prog=f"{Path(sys.argv[0]).name} verify-bundle",
        description="Verify the member inventory and SHA-256 hashes of one or more incident bundle ZIPs.",
    )
    parser.add_argument("bundles", metavar="bundle", nargs="*", help="incident ZIPs containing manifests")
    parser.add_argument("--bundle-dir", metavar="DIR", help="discover ZIPs recursively in a committed directory (default revision: HEAD)")
    parser.add_argument("--changed-since", metavar="REF", help="with --bundle-dir, select ZIPs added or changed since this Git revision")
    parser.add_argument("--batch", action="store_true", help="use the batch report even for one ZIP, including archive errors")
    parser.add_argument("--replay", action="store_true", help="run verified rules and fixtures offline with promtool")
    parser.add_argument("--promtool", metavar="PATH", help="promtool executable for --replay (default: promtool on PATH)")
    parser.add_argument("--bundle-ref", help="read all bundles and the optional coverage policy from this Git revision")
    parser.add_argument("--repo", type=Path, help="Git repository for --bundle-ref or --bundle-dir (default: current directory)")
    parser.add_argument("--bundle-coverage-policy", type=Path, help="JSON file with sample coverage checks for each bundle")
    parser.add_argument("--max-gap", metavar="DURATION", help="check gaps against a positive duration in every bundle")
    add_required_metric_option(parser)
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown", help="report format (default: markdown)")
    add_report_paths(parser)
    args = parser.parse_args(argv)
    if bool(args.bundles) == (args.bundle_dir is not None):
        parser.error("provide either one or more bundle paths or --bundle-dir")
    if args.changed_since is not None and args.bundle_dir is None:
        parser.error("--changed-since requires --bundle-dir")
    if args.promtool is not None and not args.replay:
        parser.error("--promtool requires --replay")
    if args.bundle_dir is not None and args.bundle_ref is None:
        args.bundle_ref = "HEAD"
    if args.repo is not None and args.bundle_ref is None:
        parser.error("--repo requires --bundle-ref or --bundle-dir")
    if args.bundle_coverage_policy is not None and (args.max_gap is not None or args.required_metrics is not None):
        parser.error("--bundle-coverage-policy cannot be combined with --max-gap or --require-metric")
    try:
        validate_report_paths(args.json_report, args.junit_report)
        shared_policy = parse_coverage_policy(args.max_gap, args.required_metrics)
        repo = args.repo or Path(".")
        commit = resolve_commit(repo, args.bundle_ref) if args.bundle_ref is not None else None
        available, entries, selection = select_verification_bundles(args, repo, commit)
        paths = available if entries is None else list(entries)
        promtool = None
        if args.replay:
            executable = args.promtool if args.promtool is not None else "promtool"
            promtool = require_promtool(executable) if paths else executable
        policies, origin = prepare_bundle_coverage_policies(
            args.bundle_coverage_policy, available, repo, commit, shared_policy=shared_policy,
        )
        if len(paths) == 1 and not args.batch and selection is None:
            path = paths[0] if commit else Path(paths[0])
            report = verify_bundle(path, policies[paths[0]], repo=repo, commit=commit, promtool=promtool)
            status = int(verification_status(report) != "passed")
        else:
            report, status = verify_bundle_batch(paths, policies, repo, commit, entries, promtool=promtool)
        if selection is not None:
            report["selection"] = selection
        if commit is not None:
            report["bundle_commit"] = commit
        if origin is not None:
            report["policy"] = origin
        if args.json_report is not None or args.junit_report is not None:
            junit_document = build_verification_junit_report(report) if args.junit_report is not None else None
            write_reports(report, args.json_report, args.junit_report, junit_document)
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        parser.exit(2, f"error: {exc}\n")
    if args.format == "json":
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print_verification_report(report)
    return status


def plan_capture_main(argv):
    parser = argparse.ArgumentParser(
        prog=f"{Path(sys.argv[0]).name} plan-capture",
        description="Find candidate raw metric selectors for alerts and their recording-rule dependencies.",
    )
    parser.add_argument("rules", metavar="rule-file", nargs="+", type=Path, help="native Prometheus rule files")
    parser.add_argument("--alertname", required=True, action="append", help="alert rule name (repeatable)")
    parser.add_argument("--show-group-dependencies", action="store_true",
                        help="list possible recording-rule reads across groups and their source files")
    parser.add_argument("--prometheus-url", required=True, help="Prometheus server providing /api/v1/parse_query")
    add_prometheus_connection_options(parser)
    args = parse_capture_args(parser, argv)
    if any(not name.strip() for name in args.alertname):
        parser.error("--alertname must not be empty")
    from capture_planner import plan_capture

    try:
        request_json = prometheus_client(args)
        sources = read_rule_sources(args.rules)
        report = plan_capture(sources, args.alertname, lambda expression: fetch_promql_ast(request_json, expression),
                              show_group_dependencies=args.show_group_dependencies)
    except (ValueError, TypeError, KeyError, OSError, RecursionError) as exc:
        parser.exit(2, f"error: {exc}\n")
    print(json.dumps(report, ensure_ascii=False, indent=2))


def snapshot_main(argv):
    parser = argparse.ArgumentParser(
        prog=f"{Path(sys.argv[0]).name} snapshot",
        description="Save raw Prometheus samples in a matrix JSON file for offline fixture generation.",
    )
    parser.add_argument("config", type=Path, help="capture window and selectors (JSON)")
    add_capture_source_options(parser)
    parser.add_argument("--output", required=True, type=Path, help="new matrix JSON file")
    args = parse_capture_args(parser, argv)
    try:
        policy = parse_coverage_policy(args.max_gap, args.required_metrics)
        config = read_json(args.config)
        (start, begin_ms), (end, end_ms) = capture_window(config)
        samples = load_capture_samples(args, config, end, begin_ms, end_ms, allow_empty=policy is not None)
        check_capture_coverage(samples, start, end, policy)
        write_matrix_snapshot(args.output, samples, begin_ms)
    except FileExistsError:
        parser.exit(1, f"error: output file already exists: {args.output}\n")
    except (ValueError, KeyError, TypeError, AttributeError, InvalidOperation, OSError) as exc:
        parser.exit(1, f"error: {exc}\n")
    sample_count = sum(len(series.samples) for series in samples.values())
    print(f"Wrote {args.output} ({len(samples)} series, {sample_count} samples).")


def inspect_main(argv):
    parser = argparse.ArgumentParser(
        prog=f"{Path(sys.argv[0]).name} inspect",
        description="Report observed sample coverage and time gaps in a Prometheus capture window.",
    )
    parser.add_argument("config", type=Path, help="capture window and selectors (JSON)")
    add_capture_source_options(parser)
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown", help="report format (default: markdown)")
    args = parse_capture_args(parser, argv)
    try:
        policy = parse_coverage_policy(args.max_gap, args.required_metrics)
        config = read_json(args.config)
        (start, begin_ms), (end, end_ms) = capture_window(config)
        samples = load_capture_samples(args, config, end, begin_ms, end_ms, allow_empty=True)
        report = build_coverage_report(samples, start, end, policy)
    except (ValueError, KeyError, TypeError, AttributeError, InvalidOperation, OSError, OverflowError) as exc:
        parser.exit(2, f"error: {exc}\n")
    if args.format == "json":
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print_coverage_report(report)
    return int(not coverage_passed(report))


def pack_working_inputs(inventory, output, base_dir):
    from fixture_archive import write_input_archive

    if not base_dir.is_dir():
        raise ValueError(f"input base directory does not exist or is not a directory: {str(base_dir)!r}")
    if os.path.lexists(output):
        raise FileExistsError(f"fixture input archive output already exists: {str(output)!r}")
    with new_output_file(output, "w+b") as stream:
        write_input_archive(inventory, stream, base_dir)


def pack_inputs_main(argv):
    parser = argparse.ArgumentParser(
        prog=f"{Path(sys.argv[0]).name} pack-inputs",
        description="Pack the working fixture inputs recorded in a comparison report for offline replay.",
    )
    parser.add_argument("report", help="recorded comparison JSON, or '-' to read it from stdin")
    parser.add_argument("--base-dir", type=Path, default=Path("."),
                        help="directory for relative input paths (default: current working directory)")
    parser.add_argument("--output", type=Path, required=True, help="new working fixture input ZIP")
    args = parser.parse_args(argv)
    try:
        inventory = load_fixture_inputs_manifest(args.report)
        pack_working_inputs(inventory, args.output, args.base_dir)
    except (OSError, ValueError) as exc:
        parser.exit(2, f"error: {exc}\n")
    print(f"Packed {len(inventory.files)} working inputs into {args.output} (input SHA-256 {inventory.sha256()}).")
    return 0


def verify_inputs_main(argv):
    parser = argparse.ArgumentParser(
        prog=f"{Path(sys.argv[0]).name} verify-inputs",
        description="Check local working files against the individual SHA-256 hashes in a comparison report.",
    )
    parser.add_argument("report", help="recorded comparison JSON, or '-' to read it from stdin")
    parser.add_argument("--base-dir", type=Path, default=Path("."),
                        help="directory for relative input paths (default: current working directory)")
    args = parser.parse_args(argv)
    from fixture_inputs import InputInventory, describe_drift, open_regular_input

    try:
        if not args.base_dir.is_dir():
            raise ValueError(f"input base directory does not exist or is not a directory: {str(args.base_dir)!r}")
        expected = load_fixture_inputs_manifest(args.report)
        actual = InputInventory()
        for row in expected.files:
            role, path = row["role"], row["path"]
            try:
                with open_regular_input(args.base_dir / path) as source:
                    actual.add(role, path, stream_sha256(source))
            except (OSError, UnicodeError) as exc:
                actual.unreadable(role, path, exc)
        if diagnostic := describe_drift(expected, actual):
            raise ValueError(diagnostic)
    except (OSError, ValueError) as exc:
        parser.exit(2, f"error: {exc}\n")
    count = len(actual.files)
    print(f"Verified {count} working input{'s' if count != 1 else ''} (SHA-256 {actual.sha256()}).")
    return 0


def main():
    if sys.argv[1:2] == ["record"]:
        from alert_recording import record_main

        return record_main(sys.argv[2:])
    if sys.argv[1:2] == ["demo"]:
        from incident_to_promtool_demo.payment_replay import demo_main

        return demo_main(sys.argv[2:])
    if sys.argv[1:2] == ["bundle"]:
        return bundle_main(sys.argv[2:])
    if sys.argv[1:2] == ["verify-bundle"]:
        return verify_bundle_main(sys.argv[2:])
    if sys.argv[1:2] == ["redact-bundle"]:
        from bundle_redaction import redact_bundle_main

        return redact_bundle_main(sys.argv[2:])
    if sys.argv[1:2] == ["verify-inputs"]:
        return verify_inputs_main(sys.argv[2:])
    if sys.argv[1:2] == ["pack-inputs"]:
        return pack_inputs_main(sys.argv[2:])
    if sys.argv[1:2] == ["plan-capture"]:
        return plan_capture_main(sys.argv[2:])
    if sys.argv[1:2] == ["prepare-routing-capture"]:
        from routing_capture import prepare_routing_capture_main

        return prepare_routing_capture_main(sys.argv[2:])
    if sys.argv[1:2] == ["check-routing"]:
        from alertmanager_routing import check_routing_main

        return check_routing_main(sys.argv[2:])
    if sys.argv[1:2] == ["compare-routing"]:
        from alertmanager_routing import compare_routing_main

        return compare_routing_main(sys.argv[2:])
    if sys.argv[1:2] == ["snapshot"]:
        return snapshot_main(sys.argv[2:])
    if sys.argv[1:2] == ["inspect"]:
        return inspect_main(sys.argv[2:])
    if sys.argv[1:2] == ["timeline"]:
        return timeline_main(sys.argv[2:])
    if sys.argv[1:2] == ["compare"]:
        return compare_main(sys.argv[2:])
    if sys.argv[1:2] == ["compare-candidates"]:
        from candidate_comparison import candidates_main

        return candidates_main(sys.argv[2:])
    if sys.argv[1:2] == ["export-candidate"]:
        from candidate_export import export_candidate_main

        return export_candidate_main(sys.argv[2:])
    if sys.argv[1:2] == ["compare-bundle"]:
        return compare_bundle_main(sys.argv[2:])
    if sys.argv[1:2] == ["export-rules"]:
        return export_rules_main(sys.argv[2:])
    parser = argparse.ArgumentParser(
        description=__doc__, epilog="Try demo --help to replay a payment incident or test alert timing settings. "
        "Use prepare-routing-capture --help to replay alert labels from a webhook or an Alertmanager API export. "
        "See bundle --help for portable captures, verify-bundle --help for archive checks, "
        "redact-bundle --help to list or mask label values before sharing, "
        "verify-inputs --help to check local replay inputs, pack-inputs --help to archive them, "
        "plan-capture --help for metric selectors, "
        "check-routing --help to test Alertmanager receiver selection, "
        "compare-routing --help to compare receivers before and after a routing change, "
        "snapshot --help for sample capture, record --help to generate tests from observed alerts, "
        "inspect --help for sample coverage, timeline --help for firing times, "
        "compare --help and compare-bundle --help for rule comparisons, compare-candidates --help for multiple rulesets "
        "or to retest a passing-rules archive, export-candidate --help to inspect patches, reports and tested rules, "
        "and export-rules --help for Kubernetes manifests."
    )
    parser.add_argument("config", type=Path, help="incident window and expected alert states (JSON)")
    add_capture_source_options(parser)
    add_fixture_generation_options(parser)
    parser.add_argument("--summary-format", choices=("text", "json"), default="text",
                        help="write a plain-text or JSON capture summary to stdout (default: text)")
    parser.add_argument("--output", required=True, type=Path, help="new promtool YAML test file")
    args = parse_capture_args(parser)
    try:
        summary = generate(args)
    except FileExistsError:
        parser.exit(1, f"error: output file already exists: {args.output}\n")
    except (ValueError, KeyError, TypeError, AttributeError, InvalidOperation, OSError) as exc:
        parser.exit(1, f"error: {exc}\n")
    print_capture_summary(summary, args.summary_format)


def print_capture_summary(summary, summary_format, *, destination=None):
    if summary_format == "json":
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return
    target = destination or summary["fixture_path"]
    print(f"Wrote {target} ({summary['series_count']} series, {summary['checkpoint_count']} checkpoints).")
    if counts := summary.get("nonfinite_samples"):
        print(f"Included non-finite samples ({format_nonfinite_counts(counts)}).")
    if summary["sampling_mode"].startswith("auto_"):
        print(f"Automatically selected a {as_duration(summary['sample_interval_ms'])} sample interval.")
    shift = summary["max_shift_ms"]
    if shift:
        print(f"Shifted off-grid samples forward by up to {shift} ms.", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
