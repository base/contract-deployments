#!/usr/bin/env python3
"""Manage commit-keyed Forge dependency caches for contract-deployments."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import errno
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
from typing import Iterator

COMMIT_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}\Z")
SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}\Z")
CACHE_SLOT_RE = re.compile(r"^[0-9a-f]{40}-[0-9a-f]{12}\Z")
SLOT_LOCK_RE = re.compile(r"^\.[0-9a-f]{40}-[0-9a-f]{12}\.lock\Z")
PID_TEMP_RE = re.compile(r"^\.(?:tmp|stale|lib-copy|lib-old)-([0-9]+)-")
CACHE_TEMP_RE = re.compile(r"^\.(?:tmp|stale)-([0-9]+)-")
CACHE_LOCK_NAME = ".cache.lock"
COMPLETE_MARKER = ".complete"
MINIMAL_FOUNDRY_TOML = "[profile.default]\nlibs = ['lib']\n"
DIGEST_CHUNK_SIZE = 1024 * 1024
FALSY_ENV_VALUES = frozenset({"", "0", "false", "no", "off"})


def validate_commit(commit: str) -> str:
    """Validate BASE_CONTRACTS_COMMIT as an immutable 40-character hexadecimal SHA."""
    if not commit or not COMMIT_SHA_RE.fullmatch(commit):
        raise ValueError(
            f"Invalid BASE_CONTRACTS_COMMIT {commit!r}: must be a 40-character hexadecimal commit SHA"
        )
    return commit.lower()


def dep_dir_name(spec: str) -> str:
    """Return the lib/ subdirectory name Foundry creates for a forge install spec."""
    if not spec or spec.startswith("-") or any(ch.isspace() or ch == "\0" for ch in spec):
        raise ValueError(f"Invalid forge dependency spec {spec!r}")
    head = spec.split("/", 1)[0]
    name = (head.split("=", 1)[0] if "=" in head else spec.rsplit("/", 1)[-1].split("@", 1)[0]).removesuffix(".git")
    if not name or name in (".", "..") or "/" in name or "\\" in name:
        raise ValueError(f"Cannot determine library directory name from forge dependency spec {spec!r}")
    return name


def expected_dep_dirs(base_deps: list[str] | tuple[str, ...]) -> tuple[str, ...]:
    """Return the ordered unique lib/ directory names expected for base_deps + base/contracts."""
    seen: set[str] = set()
    ordered: list[str] = []
    for name in [*(dep_dir_name(spec) for spec in base_deps), "contracts"]:
        if name not in seen:
            seen.add(name)
            ordered.append(name)
    return tuple(ordered)


def compute_cache_key(commit: str, base_deps: list[str] | tuple[str, ...]) -> str:
    """Return the deterministic cache slot name for a contracts pin and base deps."""
    validated = validate_commit(commit)
    deps_digest = hashlib.sha256("\n".join(base_deps).encode("utf-8")).hexdigest()[:12]
    return f"{validated}-{deps_digest}"


def _raise_walk_error(error: OSError) -> None:
    raise error


def compute_tree_digest(lib_dir: Path) -> str:
    """Return a deterministic SHA-256 digest of directories, symlinks, files, and exec bits under lib_dir."""
    hasher = hashlib.sha256()
    root_str = str(lib_dir)

    for dirpath, dirnames, filenames in os.walk(
        root_str,
        topdown=True,
        followlinks=False,
        onerror=_raise_walk_error,
    ):
        dirnames.sort()
        filenames.sort()
        rel_dir = os.path.relpath(dirpath, root_str)
        prefix = "" if rel_dir == "." else rel_dir.replace(os.sep, "/") + "/"

        # Walk directory entries in deterministic order, handling symlinked dirs without descending.
        real_subdirs: list[str] = []
        for name in dirnames:
            full = os.path.join(dirpath, name)
            rel = prefix + name
            st = os.lstat(full)
            if stat.S_ISLNK(st.st_mode):
                target = os.readlink(full)
                hasher.update(f"L\0{rel}\0{target}\0".encode("utf-8", errors="surrogateescape"))
            else:
                hasher.update(f"D\0{rel}\0".encode("utf-8", errors="surrogateescape"))
                real_subdirs.append(name)
        dirnames[:] = real_subdirs

        for name in filenames:
            full = os.path.join(dirpath, name)
            rel = prefix + name
            st = os.lstat(full)
            if stat.S_ISLNK(st.st_mode):
                target = os.readlink(full)
                hasher.update(f"L\0{rel}\0{target}\0".encode("utf-8", errors="surrogateescape"))
            elif stat.S_ISREG(st.st_mode):
                file_hash = hashlib.sha256()
                with open(full, "rb") as fh:
                    while True:
                        chunk = fh.read(DIGEST_CHUNK_SIZE)
                        if not chunk:
                            break
                        file_hash.update(chunk)
                exec_bit = 1 if (st.st_mode & 0o111) else 0
                hasher.update(
                    f"F\0{rel}\0{exec_bit}\0{st.st_size}\0{file_hash.hexdigest()}\0".encode(
                        "utf-8", errors="surrogateescape"
                    )
                )
            else:
                raise ValueError(f"Unsupported non-regular entry in cache tree: {full}")

    return hasher.hexdigest()


def is_cache_valid(
    slot_dir: Path,
    expected_dirs: tuple[str, ...],
    *,
    commit: str | None = None,
    base_deps: list[str] | tuple[str, ...] | None = None,
) -> bool:
    """Return True only when slot_dir has all expected deps and matches its recorded tree SHA-256."""
    marker_path = slot_dir / COMPLETE_MARKER
    lib_dir = slot_dir / "lib"
    if (
        slot_dir.is_symlink()
        or not slot_dir.is_dir()
        or marker_path.is_symlink()
        or not marker_path.is_file()
        or lib_dir.is_symlink()
        or not lib_dir.is_dir()
    ):
        return False

    try:
        marker = json.loads(marker_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(marker, dict):
        return False

    recorded_digest = marker.get("tree_sha256")
    if not isinstance(recorded_digest, str) or not SHA256_HEX_RE.fullmatch(recorded_digest):
        return False
    if commit is not None and marker.get("commit") != commit:
        return False
    if base_deps is not None and marker.get("base_deps") != list(base_deps):
        return False
    if not all((lib_dir / name).is_dir() and not (lib_dir / name).is_symlink() for name in expected_dirs):
        return False

    try:
        actual_digest = compute_tree_digest(lib_dir)
    except (OSError, ValueError):
        return False
    return hmac.compare_digest(actual_digest, recorded_digest)


def _chmod_and_retry(func, path: str, _exc) -> None:
    """Add owner rwx bits on restricted entries (e.g. .git/objects or chmod 000 dirs) and retry removal."""
    parent = os.path.dirname(path)
    if parent:
        try:
            os.chmod(parent, os.stat(parent).st_mode | stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR)
        except OSError:
            pass
    try:
        if not os.path.islink(path):
            mode = os.lstat(path).st_mode
            extra = stat.S_IRUSR | stat.S_IWUSR | (stat.S_IXUSR if stat.S_ISDIR(mode) else 0)
            os.chmod(path, mode | extra)
    except OSError:
        pass
    if func in (os.unlink, os.rmdir, os.remove):
        func(path)
    elif os.path.isdir(path) and not os.path.islink(path):
        _remove_path(Path(path), ignore_errors=False, _allow_chmod_retry=False)


def _remove_path(path: Path, *, ignore_errors: bool = True, _allow_chmod_retry: bool = True) -> None:
    """Remove a file, symlink, or directory tree safely, handling read-only entries."""
    if not os.path.lexists(path):
        return
    try:
        if path.is_symlink() or not path.is_dir():
            try:
                path.unlink(missing_ok=True)
            except PermissionError:
                if not _allow_chmod_retry:
                    raise
                _chmod_and_retry(os.unlink, str(path), None)
        elif not _allow_chmod_retry:
            shutil.rmtree(path)
        elif sys.version_info >= (3, 12):
            shutil.rmtree(path, onexc=_chmod_and_retry)
        else:
            shutil.rmtree(path, onerror=_chmod_and_retry)
    except OSError:
        if not ignore_errors:
            raise


def _pid_alive(pid: int) -> bool:
    """Return True if a process with pid appears to exist."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError as error:
        return error.errno != errno.ESRCH
    return True


def _sweep_dead_temp_entries(directory: Path, prefixes: tuple[str, ...]) -> None:
    """Best-effort cleanup of temp/stale directories left behind by killed processes."""
    if not directory.is_dir():
        return
    try:
        entries = list(directory.iterdir())
    except OSError:
        return
    for entry in entries:
        if not entry.name.startswith(prefixes):
            continue
        match = PID_TEMP_RE.match(entry.name)
        if not match:
            continue
        pid = int(match.group(1))
        if pid != os.getpid() and not _pid_alive(pid):
            _remove_path(entry)


def _acquire_slot_lock(lock_file, key: str, *, exclusive: bool = True) -> None:
    """Acquire a shared or exclusive flock, printing a notice when waiting on another process."""
    lock_mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
    try:
        fcntl.flock(lock_file.fileno(), lock_mode | fcntl.LOCK_NB)
    except BlockingIOError:
        print(f"forge-deps: waiting for cache lock ({key})...", file=sys.stderr, flush=True)
        fcntl.flock(lock_file.fileno(), lock_mode)


def _clean_forge_env() -> dict[str, str]:
    """Strip FOUNDRY_* overrides so forge install always roots inside its temp directory."""
    return {k: v for k, v in os.environ.items() if not k.startswith("FOUNDRY_")}


def _terminate_process_group(proc: subprocess.Popen) -> None:
    """Terminate proc and any child processes (such as git clones) in its process group."""
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=2)
    except BaseException:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            proc.wait(timeout=5)
        except BaseException:
            pass


def _run_subprocess_group(cmd: list[str], *, cwd: Path, env: dict[str, str]) -> int:
    """Run cmd in a dedicated process group and clean up the whole group on interrupt."""
    proc = subprocess.Popen(cmd, cwd=cwd, env=env, start_new_session=True)
    try:
        return proc.wait()
    except BaseException:
        _terminate_process_group(proc)
        raise


def _resolve_forge_install_cmd(
    mise_exec: list[str] | tuple[str, ...],
    repo_root: Path | None,
    base_deps: list[str] | tuple[str, ...],
    normalized_commit: str,
) -> list[str]:
    """Build the forge install command, keeping mise pinned to repo_root regardless of cache_dir."""
    install_args = [
        "install",
        "--no-git",
        *base_deps,
        f"github.com/base/contracts@{normalized_commit}",
    ]
    if mise_exec and repo_root is not None and Path(mise_exec[0]).name == "mise":
        which = subprocess.run(
            [mise_exec[0], "-C", str(repo_root), "which", "forge"],
            text=True,
            capture_output=True,
        )
        if which.returncode != 0 or not which.stdout.strip():
            detail = which.stderr.strip() or which.stdout.strip()
            raise RuntimeError(
                f"mise failed to resolve pinned forge from {repo_root} (run 'make bootstrap-mise' first): {detail}"
            )
        return [which.stdout.strip(), *install_args]
    return [*mise_exec, "forge", *install_args]


def _install_into_temp(
    project_dir: Path,
    parent_dir: Path,
    normalized_commit: str,
    base_deps: list[str] | tuple[str, ...],
    expected_dirs: tuple[str, ...],
    mise_exec: list[str] | tuple[str, ...],
    repo_root: Path | None,
) -> Path:
    """Run forge install into a fresh temp directory under parent_dir and validate expected libs."""
    del project_dir  # Cache slots are keyed only by (commit, base_deps), never by project foundry.toml.
    parent_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix=f".tmp-{os.getpid()}-", dir=parent_dir))
    try:
        # Always write a minimal foundry.toml so cached lib/ never depends on project_dir settings.
        (tmp_dir / "foundry.toml").write_text(MINIMAL_FOUNDRY_TOML, encoding="utf-8")

        cmd = _resolve_forge_install_cmd(mise_exec, repo_root, base_deps, normalized_commit)
        returncode = _run_subprocess_group(cmd, cwd=tmp_dir, env=_clean_forge_env())
        if returncode != 0:
            raise RuntimeError(f"forge install failed with exit code {returncode}")

        tmp_lib = tmp_dir / "lib"
        if tmp_lib.is_symlink() or not tmp_lib.is_dir():
            raise RuntimeError("forge install completed without creating lib/")
        missing = [
            name
            for name in expected_dirs
            if (tmp_lib / name).is_symlink() or not (tmp_lib / name).is_dir()
        ]
        if missing:
            raise RuntimeError(f"forge install completed with missing lib directories: {', '.join(missing)}")

        (tmp_dir / "foundry.toml").unlink(missing_ok=True)
        return tmp_dir
    except BaseException:
        _remove_path(tmp_dir)
        raise


def _evict_and_promote(
    tmp_dir: Path,
    slot_dir: Path,
    cache_dir: Path,
    expected_dirs: tuple[str, ...],
    *,
    commit: str | None = None,
    base_deps: list[str] | tuple[str, ...] | None = None,
) -> bool:
    """Promote tmp_dir into slot_dir while the caller holds the exclusive slot lock.

    Returns True if tmp_dir was promoted, or False if an already-valid slot was kept.
    """
    if is_cache_valid(slot_dir, expected_dirs, commit=commit, base_deps=base_deps):
        _remove_path(tmp_dir)
        return False

    stale_path: Path | None = None
    promoted = False
    try:
        if os.path.lexists(slot_dir):
            stale_path = cache_dir / f".stale-{os.getpid()}-{secrets.token_hex(4)}"
            os.rename(slot_dir, stale_path)
        os.rename(tmp_dir, slot_dir)
        promoted = True
    except BaseException:
        if stale_path is not None and os.path.lexists(stale_path) and not os.path.lexists(slot_dir):
            try:
                os.rename(stale_path, slot_dir)
            except OSError:
                pass
        raise
    finally:
        if promoted and stale_path is not None and os.path.lexists(stale_path):
            _remove_path(stale_path)
    return True


@contextmanager
def _open_cache_lock(cache_dir: Path, *, exclusive: bool, create: bool) -> Iterator[bool]:
    """Acquire cache_dir/.cache.lock with inode verification so clean_cache serializes with readers/writers."""
    lock_path = cache_dir / CACHE_LOCK_NAME
    while True:
        if create:
            cache_dir.mkdir(parents=True, exist_ok=True)
        elif not os.path.lexists(cache_dir):
            yield False
            return

        try:
            lock_file = lock_path.open("a+", encoding="utf-8")
        except FileNotFoundError:
            if not create:
                yield False
                return
            continue

        try:
            _acquire_slot_lock(lock_file, "cache", exclusive=exclusive)
            try:
                fd_stat = os.fstat(lock_file.fileno())
                path_stat = os.lstat(lock_path)
            except FileNotFoundError:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
                if not create:
                    yield False
                    return
                continue

            if fd_stat.st_ino != path_stat.st_ino or fd_stat.st_dev != path_stat.st_dev:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
                continue

            try:
                yield True
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            return
        finally:
            lock_file.close()


@contextmanager
def _locked_cached_lib(
    project_dir: Path,
    cache_dir: Path,
    commit: str,
    base_deps: list[str] | tuple[str, ...],
    mise_exec: list[str] | tuple[str, ...] = (),
    repo_root: Path | None = None,
) -> Iterator[tuple[Path, bool]]:
    """Ensure the commit-keyed cache slot is valid and yield (slot_dir/lib, hit) under LOCK_SH."""
    normalized_commit = validate_commit(commit)
    expected_dirs = expected_dep_dirs(base_deps)
    key = compute_cache_key(normalized_commit, base_deps)
    slot_dir = cache_dir / key

    with _open_cache_lock(cache_dir, exclusive=False, create=True):
        lock_path = cache_dir / f".{key}.lock"
        with lock_path.open("a+", encoding="utf-8") as lock_file:
            _acquire_slot_lock(lock_file, key, exclusive=False)
            try:
                if is_cache_valid(slot_dir, expected_dirs, commit=normalized_commit, base_deps=base_deps):
                    yield slot_dir / "lib", True
                    return
            except BaseException:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
                raise
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

            _acquire_slot_lock(lock_file, key, exclusive=True)
            try:
                _sweep_dead_temp_entries(cache_dir, (".tmp-", ".stale-"))
                if is_cache_valid(slot_dir, expected_dirs, commit=normalized_commit, base_deps=base_deps):
                    # Convert to LOCK_SH so concurrent readers can proceed; cache_lock stays LOCK_SH,
                    # and any intervening lock-respecting slot writer preserves a valid slot.
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_SH)
                    yield slot_dir / "lib", True
                    return

                if os.path.lexists(slot_dir):
                    print(f"forge-deps: cache slot {key} failed integrity check; reinstalling", file=sys.stderr)

                tmp_dir = _install_into_temp(
                    project_dir, cache_dir, normalized_commit, base_deps, expected_dirs, mise_exec, repo_root
                )
                try:
                    tree_digest = compute_tree_digest(tmp_dir / "lib")
                    marker_payload = (
                        json.dumps(
                            {
                                "commit": normalized_commit,
                                "base_deps": list(base_deps),
                                "expected_dirs": list(expected_dirs),
                                "tree_sha256": tree_digest,
                            },
                            indent=2,
                        )
                        + "\n"
                    )
                    (tmp_dir / COMPLETE_MARKER).write_text(marker_payload, encoding="utf-8")
                    promoted = _evict_and_promote(
                        tmp_dir,
                        slot_dir,
                        cache_dir,
                        expected_dirs,
                        commit=normalized_commit,
                        base_deps=base_deps,
                    )
                except BaseException:
                    _remove_path(tmp_dir)
                    raise

                # Convert to LOCK_SH so concurrent readers can copy; cache_lock stays LOCK_SH to block
                # clean_cache, and any intervening lock-respecting slot writer preserves a valid slot.
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_SH)
                yield slot_dir / "lib", not promoted
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def ensure_cached(
    project_dir: Path,
    cache_dir: Path,
    commit: str,
    base_deps: list[str] | tuple[str, ...],
    mise_exec: list[str] | tuple[str, ...] = (),
    repo_root: Path | None = None,
) -> tuple[Path, bool]:
    """Ensure the commit-keyed cache slot exists and passes integrity checks."""
    with _locked_cached_lib(project_dir, cache_dir, commit, base_deps, mise_exec, repo_root) as result:
        return result


def _is_known_cache_entry(name: str) -> bool:
    return bool(
        name == CACHE_LOCK_NAME
        or CACHE_SLOT_RE.fullmatch(name)
        or SLOT_LOCK_RE.fullmatch(name)
        or CACHE_TEMP_RE.match(name)
    )


def _validate_cache_contents(cache_dir: Path, cache_dir_raw: str) -> None:
    if cache_dir.is_symlink() or not cache_dir.is_dir():
        raise ValueError(f"Refusing to clean non-directory FORGE_DEPS_CACHE_DIR={cache_dir_raw!r}")
    unexpected = sorted(entry.name for entry in cache_dir.iterdir() if not _is_known_cache_entry(entry.name))
    if unexpected:
        sample = ", ".join(unexpected[:5])
        raise ValueError(
            f"Refusing to clean FORGE_DEPS_CACHE_DIR={cache_dir_raw!r}: unexpected non-cache entries ({sample})"
        )


def clean_cache(cache_dir_raw: str, repo_root: Path) -> None:
    """Safely remove a forge-deps cache directory after path, contents, and lock validation."""
    if not cache_dir_raw or not cache_dir_raw.strip():
        raise ValueError(f"Refusing to clean unsafe FORGE_DEPS_CACHE_DIR={cache_dir_raw!r}")

    cache_dir = Path(cache_dir_raw)
    if cache_dir.is_symlink():
        raise ValueError(f"Refusing to clean symlink FORGE_DEPS_CACHE_DIR={cache_dir_raw!r}")

    resolved = cache_dir.resolve()
    protected = {
        repo_root.resolve(),
        Path.home().resolve(),
        Path.cwd().resolve(),
        Path(tempfile.gettempdir()).resolve(),
    }
    if resolved == resolved.parent or any(
        resolved == target or resolved in target.parents for target in protected
    ):
        raise ValueError(f"Refusing to clean unsafe FORGE_DEPS_CACHE_DIR={cache_dir_raw!r}")

    if not os.path.lexists(cache_dir):
        return
    # Validate contents before creating .cache.lock so non-cache directories are never modified.
    _validate_cache_contents(cache_dir, cache_dir_raw)

    with _open_cache_lock(cache_dir, exclusive=True, create=False) as locked:
        if not locked:
            return
        _validate_cache_contents(cache_dir, cache_dir_raw)
        staging = cache_dir.parent / f".deps-clean-{os.getpid()}-{secrets.token_hex(4)}"
        try:
            os.rename(cache_dir, staging)
        except OSError:
            _remove_path(cache_dir, ignore_errors=False)
            return
        _remove_path(staging, ignore_errors=False)


def _copy_tree_fast(src: Path, dst: Path) -> None:
    """Copy a dependency tree, preferring copy-on-write clones on macOS and Linux."""
    cp_cmd: list[str] | None = None
    if sys.platform == "darwin":
        cp_cmd = ["cp", "-cRp", "--", str(src), str(dst)]
    elif sys.platform.startswith("linux"):
        cp_cmd = ["cp", "-a", "--reflink=auto", "--", str(src), str(dst)]

    if cp_cmd is not None:
        try:
            result = subprocess.run(
                cp_cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if result.returncode == 0:
                return
        except OSError:
            pass
        _remove_path(dst, ignore_errors=False)

    shutil.copytree(src, dst, symlinks=True)


def activate_lib(project_dir: Path, source_lib: Path, *, move_source: bool = False) -> None:
    """Materialize project_dir/lib as an isolated writable directory."""
    project_dir.mkdir(parents=True, exist_ok=True)
    _sweep_dead_temp_entries(project_dir, (".tmp-", ".lib-copy-", ".lib-old-"))

    lib_path = project_dir / "lib"
    tmp_copy = project_dir / f".lib-copy-{os.getpid()}-{secrets.token_hex(4)}"
    old_path: Path | None = None
    swapped = False

    try:
        if move_source:
            os.rename(source_lib, tmp_copy)
        else:
            _copy_tree_fast(source_lib, tmp_copy)

        if lib_path.is_symlink() or (os.path.lexists(lib_path) and not lib_path.is_dir()):
            lib_path.unlink(missing_ok=True)
        elif lib_path.is_dir():
            old_path = project_dir / f".lib-old-{os.getpid()}-{secrets.token_hex(4)}"
            os.rename(lib_path, old_path)

        os.rename(tmp_copy, lib_path)
        swapped = True
    except BaseException:
        _remove_path(tmp_copy)
        if old_path is not None and os.path.lexists(old_path) and not os.path.lexists(lib_path):
            try:
                os.rename(old_path, lib_path)
            except OSError:
                pass
        raise
    finally:
        if swapped and old_path is not None and os.path.lexists(old_path):
            _remove_path(old_path)


def _env_flag_enabled(value: str | None) -> bool:
    if value is None:
        return False
    return value.strip().lower() not in FALSY_ENV_VALUES


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Install and activate commit-keyed Forge dependencies.")
    parser.add_argument(
        "--project-dir",
        default=None,
        help="Target Foundry project directory (PROJECT_DIR; defaults to FORGE_DEPS_PROJECT_DIR env var).",
    )
    parser.add_argument(
        "--cache-dir",
        default=None,
        help="Cache root directory (defaults to FORGE_DEPS_TARGET_CACHE_DIR env var or <repo-root>/.deps).",
    )
    parser.add_argument(
        "--repo-root",
        default=None,
        help="Repository root containing mise.toml (defaults to FORGE_DEPS_REPO_ROOT env var or repo root).",
    )
    parser.add_argument(
        "--commit",
        default=None,
        help="Pinned 40-character base/contracts commit SHA (defaults to FORGE_DEPS_COMMIT env var).",
    )
    parser.add_argument(
        "--mise-exec",
        default=None,
        help="Command prefix used to invoke forge (defaults to FORGE_DEPS_MISE_EXEC env var).",
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="Bypass the cache and perform a fresh network install directly into project_dir/lib.",
    )
    parser.add_argument(
        "--clean-cache",
        action="store_true",
        help="Safely validate and remove the forge-deps cache directory.",
    )
    parser.add_argument("deps", nargs="*", help="Base forge install specs (BASE_FORGE_DEPS).")
    return parser.parse_args(argv)


def _handle_termination_signal(signum: int, _frame) -> None:
    raise SystemExit(128 + signum)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    repo_root_raw = args.repo_root if args.repo_root is not None else os.environ.get("FORGE_DEPS_REPO_ROOT")
    repo_root = Path(repo_root_raw) if repo_root_raw else Path(__file__).resolve().parents[1]

    if args.clean_cache:
        cache_dir_raw = args.cache_dir if args.cache_dir is not None else os.environ.get("FORGE_DEPS_TARGET_CACHE_DIR")
        if cache_dir_raw is None:
            cache_dir_raw = str(repo_root / ".deps")
        try:
            clean_cache(cache_dir_raw, repo_root)
        except (OSError, ValueError) as error:
            print(f"forge-deps: {error}", file=sys.stderr)
            return 1
        return 0

    project_dir_raw = args.project_dir if args.project_dir is not None else os.environ.get("FORGE_DEPS_PROJECT_DIR", "")
    commit_raw = args.commit if args.commit is not None else os.environ.get("FORGE_DEPS_COMMIT", "")
    if not commit_raw:
        print("BASE_CONTRACTS_COMMIT must be set in .env", file=sys.stderr)
        return 1
    if not project_dir_raw:
        print("forge-deps: --project-dir (or FORGE_DEPS_PROJECT_DIR) is required", file=sys.stderr)
        return 1

    project_dir = Path(project_dir_raw)
    cache_dir_raw = args.cache_dir if args.cache_dir is not None else os.environ.get("FORGE_DEPS_TARGET_CACHE_DIR", "")
    cache_dir = Path(cache_dir_raw) if cache_dir_raw else repo_root / ".deps"
    mise_exec_raw = os.environ.get("FORGE_DEPS_MISE_EXEC", "") if args.mise_exec is None else args.mise_exec
    mise_exec = shlex.split(mise_exec_raw) if mise_exec_raw else []
    no_cache = args.no_cache or _env_flag_enabled(os.environ.get("FORGE_DEPS_BYPASS_CACHE"))

    previous_handlers: dict[int, object] = {}
    if threading_is_main_thread():
        handled_signals = [signal.SIGTERM]
        if hasattr(signal, "SIGHUP"):
            handled_signals.append(signal.SIGHUP)
        for sig in handled_signals:
            previous_handlers[sig] = signal.signal(sig, _handle_termination_signal)

    try:
        normalized_commit = validate_commit(commit_raw)
        expected_dirs = expected_dep_dirs(args.deps)
        key = compute_cache_key(normalized_commit, args.deps)

        if no_cache:
            _sweep_dead_temp_entries(project_dir, (".tmp-", ".lib-copy-", ".lib-old-"))
            tmp_dir = _install_into_temp(
                project_dir, project_dir, normalized_commit, args.deps, expected_dirs, mise_exec, repo_root
            )
            try:
                activate_lib(project_dir, tmp_dir / "lib", move_source=True)
            finally:
                _remove_path(tmp_dir)
            print(f"forge-deps: installed (no-cache, {key}) -> {project_dir / 'lib'}")
            return 0

        with _locked_cached_lib(
            project_dir, cache_dir, normalized_commit, args.deps, mise_exec, repo_root
        ) as (cached_lib, hit):
            activate_lib(project_dir, cached_lib)
    except KeyboardInterrupt:
        print("forge-deps: interrupted", file=sys.stderr)
        return 130
    except (OSError, RuntimeError, ValueError) as error:
        print(f"forge-deps: {error}", file=sys.stderr)
        return 1
    finally:
        for sig, previous in previous_handlers.items():
            signal.signal(sig, previous)

    status = "cache hit" if hit else "installed"
    print(f"forge-deps: {status} ({key}) -> {project_dir / 'lib'}")
    return 0


def threading_is_main_thread() -> bool:
    return threading.current_thread() is threading.main_thread()


if __name__ == "__main__":
    raise SystemExit(main())
