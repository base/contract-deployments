"""Unified non-interactive validated snapshot archiver for active and standby EVM tasks."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from scripts.ops import status
from scripts.ops.common import (
    REPO_ROOT_DEFAULT,
    git,
    identifier,
    iso_date,
    snapshot_files,
    validate_task_id,
)

INVOCATION_DIRS = {"config", "records", "signatures"}
INVOCATION_FILES = {"status.json"}
EPHEMERAL_DIRS = ("lib", "out", "cache")


def _validate_config_networks(task):
    configs = task / "config"
    if not configs.is_dir():
        raise ValueError(f"missing config directory: {configs}")
    networks = []
    for config in sorted(configs.iterdir()):
        identifier(config.name, "network identifier")
        if not config.is_dir():
            raise ValueError(f"unexpected config artifact: {config}")
        if os.path.lexists(config / "network.env"):
            raise ValueError("network.env is reserved for the archive snapshot")
        networks.append(config.name)
    if not networks:
        raise ValueError(f"no configured networks found under {configs}")
    signatures = task / "signatures"
    if signatures.exists() and any(path.name not in networks for path in signatures.iterdir()):
        raise ValueError("signatures must belong to a configured network")
    return networks


def _validate_finalized_status(task, kind):
    data, errors = status.check_task(task, kind)
    if errors:
        raise ValueError("invocation status is not finalized:\n" + "\n".join(errors))
    for selected, entry in data["networks"].items():
        if entry["step"] not in ("executed", "canceled"):
            raise ValueError(
                f"network {selected} is not finalized; set status.json step to executed or canceled"
            )
    return data


def _require_archive_sources(repo, task, networks):
    if not (task / "foundry.toml").exists() and not (repo / "active/evm/foundry.toml").is_file():
        raise ValueError("missing shared Foundry configuration: active/evm/foundry.toml")
    for selected in networks:
        env_path = repo / "config" / f"{selected}.env"
        if not env_path.is_file():
            raise ValueError(f"missing global network configuration: config/{selected}.env")


def _snapshot_archive_metadata(repo, target, networks):
    written = []
    foundry_target = target / "foundry.toml"
    if not foundry_target.exists():
        shutil.copy2(repo / "active/evm/foundry.toml", foundry_target)
        written.append(foundry_target)
    for selected in networks:
        network_snapshot = target / "config" / selected / "network.env"
        if os.path.lexists(network_snapshot):
            raise ValueError("network.env is reserved for the archive snapshot")
        shutil.copy2(repo / "config" / f"{selected}.env", network_snapshot)
        written.append(network_snapshot)
    return written


def archive_standby(repo, task, network, date):
    identifier(task.name, "task identifier")
    identifier(network, "network identifier")
    iso_date(date, label="task date")
    if task != repo / "standby/evm/tasks" / task.name:
        raise ValueError("task must be a canonical standby task")
    all_files = snapshot_files(task)
    invocation_paths = INVOCATION_DIRS | INVOCATION_FILES
    canonical = {
        name: data for name, data in all_files.items() if name.split("/")[0] not in invocation_paths
    }
    relative_task = task.relative_to(repo).as_posix()
    try:
        names = (
            git(repo, "ls-tree", "-r", "--name-only", "refs/remotes/origin/main", "--", relative_task)
            .decode()
            .splitlines()
        )
        main = {
            name[len(relative_task) + 1 :]: git(repo, "show", f"refs/remotes/origin/main:{name}")
            for name in names
            if name[len(relative_task) + 1 :].split("/")[0] not in invocation_paths
        }
    except subprocess.CalledProcessError:
        raise ValueError("cannot read origin/main; fetch main before archiving") from None
    if not main or canonical != main:
        raise ValueError("canonical standby files differ from main")
    configs = task / "config"
    if not (configs / network).is_dir():
        raise ValueError("selected network invocation does not exist")
    networks = _validate_config_networks(task)
    _validate_finalized_status(task, "standby")
    _require_archive_sources(repo, task, networks)
    destination = repo / "archive/evm" / f"{date}-{task.name}"
    if os.path.lexists(destination):
        raise ValueError(f"archive destination already exists: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".standby-archive-", dir=destination.parent) as staging:
        snapshot = Path(staging) / "task"
        shutil.copytree(task, snapshot)
        _snapshot_archive_metadata(repo, snapshot, networks)
        if snapshot_files(task) != all_files:
            raise ValueError("invocation changed during archive; no source files removed")
        # mkdir refuses even an empty existing destination, unlike rename on POSIX.
        destination.mkdir()
        try:
            shutil.copytree(snapshot, destination, dirs_exist_ok=True)
            archived = snapshot_files(destination)
            if any(archived.get(name) != data for name, data in all_files.items()):
                raise ValueError("archive artifact verification failed")
        except Exception:
            shutil.rmtree(destination)
            raise
    if snapshot_files(task) != all_files:
        raise ValueError("invocation changed during archive; archive retained and no source files removed")
    for name in INVOCATION_DIRS:
        source = task / name
        if source.exists():
            shutil.rmtree(source)
    for name in INVOCATION_FILES:
        source = task / name
        if source.exists():
            source.unlink()
    if snapshot_files(task) != canonical:
        raise ValueError("canonical verification failed after archive")
    print(f"Archived all finalized networks to {destination.relative_to(repo)}; standby canonical files unchanged")
    return destination


def _has_tracked_files(repo, rel_path):
    if not (repo / ".git").exists():
        return False
    try:
        output = git(repo, "ls-files", "--", rel_path)
    except subprocess.CalledProcessError:
        return False
    return bool(output.strip())


def archive_active(repo, task_id="", task_dir=None):
    if bool(task_id) == (task_dir is not None):
        if not task_id and task_dir is None:
            raise ValueError("TASK_ID is required, e.g. make archive-task TASK_ID=<task-id>")
        raise ValueError("provide only one of TASK_ID or --task")
    active_root = repo / "active/evm/tasks"
    if task_dir is not None:
        resolved = task_dir.resolve()
        if resolved.parent != active_root:
            raise ValueError(f"task must be an active EVM task under active/evm/tasks/: {task_dir}")
        task_id = resolved.name
    validate_task_id(task_id, "TASK_ID")
    task = active_root / task_id
    if not task.is_dir() or task.is_symlink():
        raise ValueError(f"no such active task: active/evm/tasks/{task_id}")
    if os.path.lexists(repo / "active/evm/records"):
        raise ValueError("move shared active/evm/records into the task before archiving")
    destination = repo / "archive/evm" / task_id
    if os.path.lexists(destination):
        raise ValueError(f"destination already exists: archive/evm/{task_id}")
    if any(os.path.lexists(task / name) for name in EPHEMERAL_DIRS):
        raise ValueError("clean local build/dependency directories (lib, out, cache) before archiving")
    all_files = snapshot_files(task)
    networks = _validate_config_networks(task)
    _validate_finalized_status(task, "active")
    _require_archive_sources(repo, task, networks)
    destination.parent.mkdir(parents=True, exist_ok=True)
    rel_source = task.relative_to(repo).as_posix()
    rel_dest = destination.relative_to(repo).as_posix()
    tracked = _has_tracked_files(repo, rel_source)
    if tracked:
        git(repo, "mv", "--", rel_source, rel_dest)
    else:
        shutil.move(str(task), str(destination))
    written = _snapshot_archive_metadata(repo, destination, networks)
    if tracked and written:
        git(repo, "add", "--", *(p.relative_to(repo).as_posix() for p in written))
    archived = snapshot_files(destination)
    if any(archived.get(name) != data for name, data in all_files.items()):
        raise ValueError("archive artifact verification failed")
    print(f"Archived active/evm/tasks/{task_id} -> archive/evm/{task_id}")
    return destination


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)

    active = sub.add_parser("active")
    active.add_argument("--repo", type=Path, default=REPO_ROOT_DEFAULT)
    active.add_argument("--task-id", default="")
    active.add_argument("--task", type=Path, default=None)

    standby = sub.add_parser("standby")
    standby.add_argument("--repo", type=Path, required=True)
    standby.add_argument("--task", type=Path, required=True)
    standby.add_argument("--network", required=True)
    standby.add_argument("--date", required=True)

    args = parser.parse_args(argv)
    try:
        if args.mode == "active":
            archive_active(args.repo.resolve(), task_id=args.task_id, task_dir=args.task)
        else:
            archive_standby(args.repo.resolve(), args.task.resolve(), args.network, args.date)
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        print(f"archive-task: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
