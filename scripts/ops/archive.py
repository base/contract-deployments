"""Unified non-interactive validated snapshot archiver for active and standby EVM tasks."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from scripts.ops import status
from scripts.ops.common import REPO_ROOT_DEFAULT, identifier, iso_date, validate_task_id

INVOCATION_DIRS = {"config", "records", "signatures"}
INVOCATION_FILES = {"status.json"}
EPHEMERAL_DIRS = ("lib", ".deps", "out", "cache", "broadcast")


def _git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args])


def _snapshot_files(directory):
    result = {}
    for path in directory.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"symlink not allowed: {path}")
        if path.is_file():
            result[path.relative_to(directory).as_posix()] = path.read_bytes()
    return result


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
    if os.path.lexists(signatures):
        if signatures.is_symlink() or not signatures.is_dir():
            raise ValueError(f"unexpected signatures artifact: {signatures}")
        if any(path.name not in networks for path in signatures.iterdir()):
            raise ValueError("signatures must belong to a configured network")
    return networks


def _validate_finalized_status(task, kind):
    data, errors = status.check_task(task, kind)
    if errors:
        label = "invocation" if kind == "standby" else "task"
        raise ValueError(f"{label} status is not finalized:\n" + "\n".join(errors))
    for selected, entry in data["networks"].items():
        if entry["step"] not in ("executed", "canceled"):
            raise ValueError(
                f"network {selected} is not finalized; set status.json step to executed or canceled"
            )
    return data


def _read_archive_metadata(repo, task, networks):
    metadata = {}
    sources = []
    local_foundry = task / "foundry.toml"
    if os.path.lexists(local_foundry):
        if local_foundry.is_symlink() or not local_foundry.is_file():
            raise ValueError("foundry.toml must be a regular file")
    else:
        shared_foundry = repo / "active/evm/foundry.toml"
        if shared_foundry.is_symlink() or not shared_foundry.is_file():
            raise ValueError("missing shared Foundry configuration: active/evm/foundry.toml")
        metadata["foundry.toml"] = shared_foundry.read_bytes()
        sources.append("active/evm/foundry.toml")
    for selected in networks:
        env_path = repo / "config" / f"{selected}.env"
        if env_path.is_symlink() or not env_path.is_file():
            raise ValueError(f"missing global network configuration: config/{selected}.env")
        metadata[f"config/{selected}/network.env"] = env_path.read_bytes()
        sources.append(f"config/{selected}.env")
    return metadata, sources


def _write_archive_metadata(target, metadata, written=None):
    if written is None:
        written = []
    for rel, content in metadata.items():
        dest = target / rel
        if os.path.lexists(dest):
            raise ValueError(f"{rel} is reserved for the archive snapshot")
        written.append(dest)
        dest.write_bytes(content)
    return written


def _check_ephemeral_dirs(task):
    if any(os.path.lexists(task / name) for name in EPHEMERAL_DIRS):
        raise ValueError(
            "clean local build/dependency directories (lib, .deps, out, cache, broadcast) before archiving"
        )


def _check_no_ignored_files(repo, rel_source):
    prefix = f"{rel_source}/"
    ignored_out = _git(
        repo, "ls-files", "--others", "--ignored", "--exclude-standard", "-z", "--", rel_source
    )
    ignored = sorted(
        entry[len(prefix) :]
        for entry in ignored_out.decode("utf-8").split("\0")
        if entry.startswith(prefix)
    )
    if ignored:
        raise ValueError(
            f"ignored local files in {rel_source}; remove them before archiving "
            f"(e.g. git clean -ffdX -- {rel_source}): " + ", ".join(ignored)
        )


def _check_clean_snapshot_sources(repo, metadata_sources):
    if not metadata_sources:
        return
    source_status = _git(
        repo, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--", *metadata_sources
    )
    dirty_sources = _parse_porcelain_z(source_status)
    if dirty_sources:
        raise ValueError(
            "uncommitted changes in archive snapshot sources; commit or revert them before archiving: "
            + ", ".join(dirty_sources)
        )


def archive_standby(repo, task, network, date):
    repo = repo.resolve()
    task = task.resolve()
    identifier(task.name, "task identifier")
    identifier(network, "network identifier")
    iso_date(date, label="task date")
    if task != repo / "standby/evm/tasks" / task.name:
        raise ValueError("task must be a canonical standby task")
    _check_ephemeral_dirs(task)
    invocation_paths = INVOCATION_DIRS | INVOCATION_FILES
    relative_task = task.relative_to(repo).as_posix()
    try:
        names = (
            _git(repo, "ls-tree", "-r", "--name-only", "refs/remotes/origin/main", "--", relative_task)
            .decode()
            .splitlines()
        )
        main = {
            name[len(relative_task) + 1 :]: _git(repo, "show", f"refs/remotes/origin/main:{name}")
            for name in names
            if name[len(relative_task) + 1 :].split("/")[0] not in invocation_paths
        }
    except subprocess.CalledProcessError:
        raise ValueError("cannot read origin/main; fetch main before archiving") from None
    _check_no_ignored_files(repo, relative_task)
    all_files = _snapshot_files(task)
    canonical = {
        name: data for name, data in all_files.items() if name.split("/")[0] not in invocation_paths
    }
    if not main or canonical != main:
        raise ValueError("canonical standby files differ from main")
    configs = task / "config"
    if not (configs / network).is_dir():
        raise ValueError("selected network invocation does not exist")
    networks = _validate_config_networks(task)
    _validate_finalized_status(task, "standby")
    metadata, metadata_sources = _read_archive_metadata(repo, task, networks)
    _check_clean_snapshot_sources(repo, metadata_sources)
    destination = repo / "archive/evm" / f"{date}-{task.name}"
    if os.path.lexists(destination):
        raise ValueError(f"archive destination already exists: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".standby-archive-", dir=destination.parent) as staging:
        snapshot = Path(staging) / "task"
        shutil.copytree(task, snapshot)
        _write_archive_metadata(snapshot, metadata)
        if _snapshot_files(task) != all_files:
            raise ValueError("invocation changed during archive; no source files removed")
        # mkdir refuses even an empty existing destination, unlike rename on POSIX.
        destination.mkdir()
        try:
            shutil.copytree(snapshot, destination, dirs_exist_ok=True)
            archived = _snapshot_files(destination)
            if archived != {**all_files, **metadata}:
                raise ValueError("archive artifact verification failed")
        except Exception:
            shutil.rmtree(destination)
            raise
    if _snapshot_files(task) != all_files:
        raise ValueError("invocation changed during archive; archive retained and no source files removed")
    for name in INVOCATION_DIRS:
        source = task / name
        if source.exists():
            shutil.rmtree(source)
    for name in INVOCATION_FILES:
        source = task / name
        if source.exists():
            source.unlink()
    if _snapshot_files(task) != canonical:
        raise ValueError("canonical verification failed after archive")
    print(f"Archived all finalized networks to {destination.relative_to(repo)}; standby canonical files unchanged")
    return destination


def _parse_porcelain_z(output, prefix=""):
    entries = output.decode("utf-8").split("\0")
    paths = []
    index = 0
    while index < len(entries):
        entry = entries[index]
        index += 1
        if not entry:
            continue
        code = entry[:2]
        path = entry[3:]
        if code[0] in ("R", "C") or code[1] in ("R", "C"):
            index += 1
        if prefix and path.startswith(prefix):
            paths.append(path[len(prefix) :])
        else:
            paths.append(path)
    return sorted(set(paths))


def _validate_active_git_state(repo, rel_source, rel_dest, metadata_sources):
    try:
        toplevel = _git(repo, "rev-parse", "--show-toplevel").decode("utf-8").strip()
    except (OSError, subprocess.CalledProcessError):
        raise ValueError("active task archival requires a git repository") from None
    if Path(toplevel).resolve() != repo:
        raise ValueError("active task archival requires a git repository")
    prefix = f"{rel_source}/"
    tracked_out = _git(repo, "ls-files", "-z", "--", rel_source)
    tracked_files = {
        entry[len(prefix) :]
        for entry in tracked_out.decode("utf-8").split("\0")
        if entry.startswith(prefix)
    }
    if not tracked_files:
        raise ValueError(
            f"{rel_source} is not tracked by git; commit all final artifacts before archiving"
        )
    status_out = _git(
        repo, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--", rel_source
    )
    dirty = _parse_porcelain_z(status_out, prefix)
    if dirty:
        raise ValueError(
            f"uncommitted changes in {rel_source}; commit or remove them before archiving: "
            + ", ".join(dirty)
        )
    _check_no_ignored_files(repo, rel_source)
    dest_tracked = _git(repo, "ls-files", "-z", "--", rel_dest)
    dest_status = _git(
        repo, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--", rel_dest
    )
    if dest_tracked or dest_status:
        raise ValueError(f"destination has existing or uncommitted git state: {rel_dest}")
    _check_clean_snapshot_sources(repo, metadata_sources)
    return tracked_files


def _rollback_active_move(repo, rel_source, rel_dest, task, destination, written):
    errors = []
    for path in written:
        result = subprocess.run(
            [
                "git",
                "-C",
                str(repo),
                "rm",
                "-qf",
                "--ignore-unmatch",
                "--",
                path.relative_to(repo).as_posix(),
            ],
            text=True,
            capture_output=True,
        )
        if result.returncode != 0:
            errors.append(result.stderr.strip() or f"git rm failed for {path}")
        if os.path.lexists(path):
            try:
                path.unlink()
            except OSError as exc:
                errors.append(f"unlink {path}: {exc}")
    if not errors and destination.exists() and not task.exists():
        result = subprocess.run(
            ["git", "-C", str(repo), "mv", "--", rel_dest, rel_source],
            text=True,
            capture_output=True,
        )
        if result.returncode != 0:
            errors.append(result.stderr.strip() or f"git mv failed for {rel_dest}")
    return errors


def archive_active(repo, task_id):
    if not task_id:
        raise ValueError("TASK_ID is required, e.g. make archive-task TASK_ID=<task-id>")
    validate_task_id(task_id, "TASK_ID")
    repo = repo.resolve()
    task = repo / "active/evm/tasks" / task_id
    if not task.is_dir() or task.is_symlink():
        raise ValueError(f"no such active task: active/evm/tasks/{task_id}")
    if os.path.lexists(repo / "active/evm/records"):
        raise ValueError("move shared active/evm/records into the task before archiving")
    destination = repo / "archive/evm" / task_id
    if os.path.lexists(destination):
        raise ValueError(f"destination already exists: archive/evm/{task_id}")
    _check_ephemeral_dirs(task)
    networks = _validate_config_networks(task)
    _validate_finalized_status(task, "active")
    metadata, metadata_sources = _read_archive_metadata(repo, task, networks)
    rel_source = task.relative_to(repo).as_posix()
    rel_dest = destination.relative_to(repo).as_posix()
    tracked_files = _validate_active_git_state(repo, rel_source, rel_dest, metadata_sources)
    all_files = _snapshot_files(task)
    if set(all_files) != tracked_files:
        raise ValueError(f"task files changed during git validation in {rel_source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    _git(repo, "mv", "--", rel_source, rel_dest)
    written = []
    try:
        _write_archive_metadata(destination, metadata, written)
        if written:
            _git(repo, "add", "--", *(p.relative_to(repo).as_posix() for p in written))
        archived = _snapshot_files(destination)
        if archived != {**all_files, **metadata}:
            raise ValueError("archive artifact verification failed")
    except Exception as error:
        rollback_errors = _rollback_active_move(repo, rel_source, rel_dest, task, destination, written)
        if rollback_errors:
            raise ValueError(
                f"{error}; rollback failed (repository may need manual cleanup): "
                + "; ".join(rollback_errors)
            ) from error
        raise
    print(f"Archived active/evm/tasks/{task_id} -> archive/evm/{task_id}")
    return destination


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)

    active = sub.add_parser("active")
    active.add_argument("--repo", type=Path, default=REPO_ROOT_DEFAULT)
    active.add_argument("--task-id", default=os.environ.get("TASK_ID", ""))

    standby = sub.add_parser("standby")
    standby.add_argument("--repo", type=Path, required=True)
    standby.add_argument("--task", type=Path, required=True)
    standby.add_argument("--network", required=True)
    standby.add_argument("--date", required=True)

    args = parser.parse_args(argv)
    try:
        if args.mode == "active":
            archive_active(args.repo, args.task_id)
        else:
            archive_standby(args.repo, args.task, args.network, args.date)
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        print(f"archive-task: {error}", file=sys.stderr)
        return 1
    return 0
