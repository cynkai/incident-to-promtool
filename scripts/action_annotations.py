"""Emit GitHub Actions errors for report findings with optional workspace file links."""

import os
from pathlib import Path
import re

from incident_to_promtool import git_output, validate_committed_path
from step_summary import excerpt


ANNOTATION_LIMIT = 10
LOG_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff]")


def log_excerpt(value, limit):
    text = LOG_CONTROLS.sub(lambda match: ascii(match[0])[1:-1], value)
    return excerpt(text, limit)


def escape_command(value, *, property_value=False):
    value = value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return value.replace(":", "%3A").replace(",", "%2C") if property_value else value


def checkout_prefix(repo, workspace):
    try:
        root = git_output(repo, "rev-parse", "--show-toplevel").removesuffix(b"\n")
        return Path(os.fsdecode(root)).resolve().relative_to(workspace.resolve())
    except (OSError, ValueError, RuntimeError):
        # Bare repositories and checkouts outside the workspace have no file link.
        return None


def file_location(relative_path):
    location = relative_path.as_posix()
    return location if len(location) <= 4096 and not LOG_CONTROLS.search(location) else None


def committed_location(prefix, path):
    if prefix is None:
        return None
    try:
        validate_committed_path(path, "file")
    except ValueError:
        return None
    return file_location(prefix / path)


def working_location(repo, workspace, path):
    try:
        target = (repo / path).resolve(strict=True)
        relative = target.relative_to(workspace.resolve())
        return file_location(relative) if target.is_file() else None
    except (OSError, ValueError, RuntimeError):
        return None


def emit_error(title, message, location=None):
    properties = "title=" + escape_command(log_excerpt(title, 256), property_value=True)
    if location is not None:
        properties += ",file=" + escape_command(location, property_value=True)
    print(f"::error {properties}::{escape_command(log_excerpt(message, 4096))}", flush=True)
