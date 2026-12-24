#!/usr/bin/env python3
"""Manage commit-keyed Forge dependency caches for contract-deployments."""

from __future__ import annotations

import argparse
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

COMMIT_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}\Z")
SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}\Z")
PID_TEMP_RE = re.compile(r"^\.(?:tmp|stale|lib-copy|lib-old)-([0-9]+)-")
COMPLETE_MARKER = ".complete"
MINIMAL_FOUNDRY_TOML = "[profile.default]\nlibs = ['lib']\n"
DIGEST_CHUNK_SIZE = 1024 * 1024


def validate_commit(commit: str) -> str:
    """Validate BASE_CONTRACTS_COMMIT as an immutable 40-character hexadecimal SHA."""
    if not commit or not COMMIT_SHA_RE.fullmatch(commit):
        raise ValueError(
            f"Invalid BASE_CONTRACTS_COMMIT {commit!r}: must be a 40-character hexadecimal commit SHA"
        )
    return commit.lower()


def dep_dir_name(spec: str) -> str:
    """Return the lib/ subdirectory name Foundry creates for a forge install spec."""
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


def compute_tree_digest(lib_dir: Path) -> str:
    """Return a deterministic SHA-256 digest of all directories, symlinks, and files under lib_dir."""
    hasher = hashlib.sha256()
    root_str = str(lib_dir)

    for dirpath, dirnames, filenames in os.walk(root_str, topdown=True, followlinks=False):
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
                hasher.update(
                    f"F\0{rel}\0{st.st_size}\0{file_hash.hexdigest()}\0".encode("utf-8", errors="surrogateescape")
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
    if not marker_path.is_file() or lib_dir.is_symlink() or not lib_dir.is_dir():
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


def _remove_path(path: Path) -> None:
    """Remove a file, symlink, or directory tree safely."""
    if path.is_symlink() or not path.is_dir():
        path.unlink(missing_ok=True)
    else:
        shutil.rmtree(path, ignore_errors=True)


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


def _acquire_slot_lock(lock_file, key: str) -> None:
    """Acquire an exclusive flock, printing a notice when waiting on another process."""
    try:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(f"forge-deps: waiting for cache lock ({key})...", file=sys.stderr, flush=True)
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)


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
    parent_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix=f".tmp-{os.getpid()}-", dir=parent_dir))
    try:
        foundry_toml = project_dir / "foundry.toml"
        if foundry_toml.is_file():
            shutil.copy2(foundry_toml, tmp_dir / "foundry.toml")
        else:
            # Keep forge install rooted inside tmp_dir even when PROJECT_DIR has no foundry.toml.
            (tmp_dir / "foundry.toml").write_text(MINIMAL_FOUNDRY_TOML, encoding="utf-8")

        cmd = _resolve_forge_install_cmd(mise_exec, repo_root, base_deps, normalized_commit)
        result = subprocess.run(cmd, cwd=tmp_dir)
        if result.returncode != 0:
            raise RuntimeError(f"forge install failed with exit code {result.returncode}")

        tmp_lib = tmp_dir / "lib"
        if not tmp_lib.is_dir():
            raise RuntimeError("forge install completed without creating lib/")
        missing = [name for name in expected_dirs if not (tmp_lib / name).is_dir()]
        if missing:
            raise RuntimeError(f"forge install completed with missing lib directories: {', '.join(missing)}")

        (tmp_dir / "foundry.toml").unlink(missing_ok=True)
        return tmp_dir
    except BaseException:
        shutil.rmtree(tmp_dir, ignore_errors=True)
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
    """Promote tmp_dir into slot_dir while the caller holds the slot lock.

    Returns True if tmp_dir was promoted, or False if an already-valid slot was kept.
    """
    if is_cache_valid(slot_dir, expected_dirs, commit=commit, base_deps=base_deps):
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return False

    if os.path.lexists(slot_dir):
        stale_path = cache_dir / f".stale-{os.getpid()}-{secrets.token_hex(4)}"
        os.rename(slot_dir, stale_path)
        _remove_path(stale_path)

    os.rename(tmp_dir, slot_dir)
    return True


def ensure_cached(
    project_dir: Path,
    cache_dir: Path,
    commit: str,
    base_deps: list[str] | tuple[str, ...],
    mise_exec: list[str] | tuple[str, ...] = (),
    repo_root: Path | None = None,
) -> tuple[Path, bool]:
    """Ensure the commit-keyed cache slot exists and passes integrity checks."""
    normalized_commit = validate_commit(commit)
    expected_dirs = expected_dep_dirs(base_deps)
    key = compute_cache_key(normalized_commit, base_deps)
    slot_dir = cache_dir / key

    if is_cache_valid(slot_dir, expected_dirs, commit=normalized_commit, base_deps=base_deps):
        return slot_dir / "lib", True

    if os.path.lexists(slot_dir):
        print(f"forge-deps: cache slot {key} failed integrity check; reinstalling", file=sys.stderr)

    cache_dir.mkdir(parents=True, exist_ok=True)
    lock_path = cache_dir / f".{key}.lock"
    with lock_path.open("a+", encoding="utf-8") as lock_file:
        _acquire_slot_lock(lock_file, key)
        try:
            _sweep_dead_temp_entries(cache_dir, (".tmp-", ".stale-"))
            if is_cache_valid(slot_dir, expected_dirs, commit=normalized_commit, base_deps=base_deps):
                return slot_dir / "lib", True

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
                shutil.rmtree(tmp_dir, ignore_errors=True)
                raise
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

    return slot_dir / "lib", not promoted


def _copy_tree_fast(src: Path, dst: Path) -> None:
    """Copy a dependency tree, preferring copy-on-write clones on macOS and Linux."""
    cp_cmd: list[str] | None = None
    if sys.platform == "darwin":
        cp_cmd = ["cp", "-cR", str(src), str(dst)]
    elif sys.platform.startswith("linux"):
        cp_cmd = ["cp", "-a", "--reflink=auto", str(src), str(dst)]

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
        _remove_path(dst)

    shutil.copytree(src, dst, symlinks=True)


def activate_lib(project_dir: Path, source_lib: Path, *, move_source: bool = False) -> None:
    """Materialize project_dir/lib as an isolated writable directory."""
    project_dir.mkdir(parents=True, exist_ok=True)
    _sweep_dead_temp_entries(project_dir, (".lib-copy-", ".lib-old-"))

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


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Install and activate commit-keyed Forge dependencies.")
    parser.add_argument("--project-dir", required=True, help="Target Foundry project directory (PROJECT_DIR).")
    parser.add_argument("--cache-dir", default="", help="Cache root directory (defaults to <repo-root>/.deps).")
    parser.add_argument(
        "--repo-root",
        default=str(Path(__file__).resolve().parents[1]),
        help="Repository root containing mise.toml (used to resolve pinned forge).",
    )
    parser.add_argument("--commit", required=True, help="Pinned 40-character base/contracts commit SHA.")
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
    parser.add_argument("deps", nargs="*", help="Base forge install specs (BASE_FORGE_DEPS).")
    return parser.parse_args(argv)


def _handle_sigterm(_signum, _frame) -> None:
    raise SystemExit(143)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    project_dir = Path(args.project_dir)
    repo_root = Path(args.repo_root)
    cache_dir = Path(args.cache_dir) if args.cache_dir else repo_root / ".deps"
    mise_exec_raw = os.environ.get("FORGE_DEPS_MISE_EXEC", "") if args.mise_exec is None else args.mise_exec
    mise_exec = shlex.split(mise_exec_raw) if mise_exec_raw else []

    previous_sigterm = None
    install_sigterm = threading_is_main_thread()
    if install_sigterm:
        previous_sigterm = signal.signal(signal.SIGTERM, _handle_sigterm)

    try:
        normalized_commit = validate_commit(args.commit)
        expected_dirs = expected_dep_dirs(args.deps)
        key = compute_cache_key(normalized_commit, args.deps)

        if args.no_cache:
            tmp_dir = _install_into_temp(
                project_dir, project_dir, normalized_commit, args.deps, expected_dirs, mise_exec, repo_root
            )
            try:
                activate_lib(project_dir, tmp_dir / "lib", move_source=True)
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)
            print(f"forge-deps: installed (no-cache, {key}) -> {project_dir / 'lib'}")
            return 0

        cached_lib, hit = ensure_cached(project_dir, cache_dir, normalized_commit, args.deps, mise_exec, repo_root)
        activate_lib(project_dir, cached_lib)
    except (OSError, RuntimeError, ValueError) as error:
        print(f"forge-deps: {error}", file=sys.stderr)
        return 1
    finally:
        if install_sigterm and previous_sigterm is not None:
            signal.signal(signal.SIGTERM, previous_sigterm)

    status = "cache hit" if hit else "installed"
    print(f"forge-deps: {status} ({key}) -> {project_dir / 'lib'}")
    return 0


def threading_is_main_thread() -> bool:
    import threading

    return threading.current_thread() is threading.main_thread()


if __name__ == "__main__":
    raise SystemExit(main())
