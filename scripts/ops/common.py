"""Shared constants and identifier/status helpers for scripts.ops."""

import datetime
from pathlib import Path
import re

REPO_ROOT_DEFAULT = Path(__file__).resolve().parents[2]

IDENTIFIER = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*\Z")
TASK_ID_DATE_PREFIX = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2})-(.+)")
FINAL_STATUS = re.compile(
    r"(EXECUTED|CANCELED)(?:\s+https?://\S+)?|\[(EXECUTED|CANCELED)\]\(https?://[^\s)]+\)"
)


def identifier(value, label):
    if not IDENTIFIER.fullmatch(value):
        raise ValueError(f"invalid {label}: {value}")
    return value


def iso_date(value, label="TASK_DATE"):
    try:
        if datetime.date.fromisoformat(value).isoformat() == value:
            return value
    except ValueError:
        pass
    raise ValueError(f"invalid {label}: {value}")


def validate_task_id(task_id, label="TASK_ID"):
    match = TASK_ID_DATE_PREFIX.fullmatch(task_id)
    if match:
        iso_date(match.group(1), label=label)
        identifier(match.group(2), label)
    else:
        identifier(task_id, label)
    return task_id


def readme_status_lines(readme, max_lines=20):
    """Return stripped values of `Status:` lines in the first `max_lines` of `readme`."""
    if not readme.is_file():
        return []
    return [
        line.removeprefix("Status:").strip()
        for line in readme.read_text(encoding="utf-8").splitlines()[:max_lines]
        if line.startswith("Status:")
    ]


def is_finalized_network(config_dir):
    """Return True when config_dir/README.md declares a single EXECUTED or CANCELED status."""
    statuses = readme_status_lines(config_dir / "README.md")
    return len(statuses) == 1 and FINAL_STATUS.fullmatch(statuses[0]) is not None
