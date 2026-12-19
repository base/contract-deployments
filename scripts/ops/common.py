"""Shared constants, identifier/status parsing, and git/env helpers for scripts.ops."""

import datetime
from pathlib import Path
import re
import subprocess

REPO_ROOT_DEFAULT = Path(__file__).resolve().parents[2]

IDENTIFIER = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*\Z")
TASK_ID_DATE_PREFIX = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2})-(.+)")
COMMIT_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}\Z")

FINAL_STATUS = re.compile(
    r"(EXECUTED|CANCELED)(?:\s+https?://\S+)?|\[(EXECUTED|CANCELED)\]\(https?://[^\s)]+\)"
)
FINAL_STATUS_PREFIX = re.compile(r"EXECUTED|CANCELED|\[(?:EXECUTED|CANCELED)\]", re.IGNORECASE)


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


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args])


def snapshot_files(directory):
    result = {}
    for path in directory.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"symlink not allowed: {path}")
        if path.is_file():
            result[path.relative_to(directory).as_posix()] = path.read_bytes()
    return result


def parse_env_inputs(path):
    result = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = re.fullmatch(r"(?:export\s+)?([A-Z0-9_]+)=([^\s#]+)", line)
        if not match:
            raise ValueError(f"invalid input in {path}: {line}")
        key, value = match.groups()
        if key in result:
            raise ValueError(f"duplicate input: {key}")
        result[key] = value
    return result


def repo_for_task(task):
    for parent in task.parents:
        if (parent / ".git").exists():
            return parent
    raise ValueError(f"{task}: cannot find repository root")
