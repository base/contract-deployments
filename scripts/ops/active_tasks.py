"""Format-check and compile Solidity files under active/evm/tasks/."""

import argparse
from collections import defaultdict
import json
import os
from pathlib import Path
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile

from scripts.ops.common import COMMIT_SHA_RE, REPO_ROOT_DEFAULT, is_finalized_network

SOL_SUBDIRS = ("src", "script", "test")
ENV_COMMIT_RE = re.compile(r"^(?:export\s+)?BASE_CONTRACTS_COMMIT\s*=\s*(.*)$")
LOCAL_FOUNDRY_SKIP = frozenset({"foundry.toml", "out", "cache", "broadcast", "records", "lib"})
MISSING_TASK_DEPS_RE = re.compile(r"No rule to make target [`']task-deps'\.")
PROBE_TIMEOUT = 60
CMD_TIMEOUT = 600


def run_subprocess(cmd, *, timeout, label, **kwargs):
    try:
        return subprocess.run(cmd, timeout=timeout, **kwargs)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{label} timed out after {timeout}s") from None


def validate_commit(commit, source):
    if not COMMIT_SHA_RE.fullmatch(commit):
        raise ValueError(f"{source}: BASE_CONTRACTS_COMMIT must be a 40-character commit SHA, got {commit!r}")
    return commit.lower()


def parse_env_commit(env_path):
    """Return BASE_CONTRACTS_COMMIT from a task .env file, or None if unset/empty."""
    commit = None
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        match = ENV_COMMIT_RE.match(line)
        if not match:
            continue
        value = match.group(1).strip()
        if value and value[0] in ("'", '"'):
            end = value.find(value[0], 1)
            if end == -1:
                raise ValueError(f"{env_path}: unterminated quote in BASE_CONTRACTS_COMMIT")
            trailing = value[end + 1 :].strip()
            if trailing and not trailing.startswith("#"):
                raise ValueError(f"{env_path}: unexpected trailing text in BASE_CONTRACTS_COMMIT")
            value = value[1:end].strip()
        else:
            value = value.split("#", 1)[0].strip()
        commit = value or None
    return validate_commit(commit, env_path) if commit else None


def discover_tasks(repo):
    """Return sorted active task Solidity files under src/, script/, and test/."""
    active_evm = repo / "active/evm"
    tasks_dir = active_evm / "tasks"
    if not tasks_dir.is_dir():
        return []
    discovered = []
    for task_dir in sorted(p for p in tasks_dir.iterdir() if p.is_dir()):
        files = sorted(
            p.relative_to(active_evm).as_posix()
            for subdir in SOL_SUBDIRS
            if (task_dir / subdir).is_dir()
            for p in (task_dir / subdir).rglob("*.sol")
            if p.is_file()
        )
        if files:
            discovered.append((task_dir, files))
    return discovered


def resolve_task_commits(task_dir):
    """Return sorted [(commit, [networks...])] pairs for pending networks, or [] if all are finalized."""
    config_dir = task_dir / "config"
    net_dirs = sorted(p for p in config_dir.iterdir() if p.is_dir()) if config_dir.is_dir() else []
    if not net_dirs:
        raise ValueError(f"{task_dir.name}: no config/*/.env found")

    pending_dirs = [d for d in net_dirs if not is_finalized_network(d)]
    if not pending_dirs:
        if not any((d / ".env").is_file() for d in net_dirs):
            raise ValueError(f"{task_dir.name}: no config/*/.env found")
        return []
    commit_networks = defaultdict(set)
    for net_dir in pending_dirs:
        env_file = net_dir / ".env"
        if not env_file.is_file():
            raise ValueError(f"{task_dir.name}/{net_dir.name}: missing .env")
        commit = parse_env_commit(env_file)
        if not commit:
            raise ValueError(f"{env_file}: BASE_CONTRACTS_COMMIT must be set")
        commit_networks[commit].add(net_dir.name)
    return [(commit, sorted(networks)) for commit, networks in sorted(commit_networks.items())]


def dep_dir_name(spec):
    """Return the lib/ subdirectory name Foundry creates for a forge install spec."""
    head = spec.split("/", 1)[0]
    name = (head.split("=", 1)[0] if "=" in head else spec.rsplit("/", 1)[-1].split("@", 1)[0]).removesuffix(".git")
    if not name:
        raise ValueError(f"Cannot determine library directory name from forge dependency spec {spec!r}")
    return name


def load_base_forge_deps(repo, make_env):
    """Return ordered ((dir_name, spec), ...) base Foundry libraries from root Makefile."""
    cmd = ["make", "-s", "--no-print-directory", "-C", str(repo), "print-base-forge-deps"]
    result = run_subprocess(
        cmd,
        timeout=PROBE_TIMEOUT,
        label="Reading BASE_FORGE_DEPS",
        env=make_env,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(
            f"Failed to read BASE_FORGE_DEPS from {repo / 'Makefile'} (exit {result.returncode}): {detail}"
        )
    specs = tuple((dep_dir_name(line), line) for line in (s.strip() for s in result.stdout.splitlines()) if line)
    if not specs:
        raise RuntimeError(f"No base Foundry libraries returned by print-base-forge-deps in {repo / 'Makefile'}")
    return specs


def has_task_deps(task_dir, probe_project_dir, commit, network, make_env):
    """Return True if the task Makefile defines non-empty work for `task-deps` on `network`."""
    if not (task_dir / "Makefile").is_file():
        return False
    probe_project_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        "make",
        "-s",
        "--no-print-directory",
        "-C",
        str(task_dir),
        f"PROJECT_DIR={probe_project_dir}",
        f"BASE_CONTRACTS_COMMIT={commit}",
        f"TASK_NETWORK={network}",
        "MISE_EXEC=",
        "-q",
        "task-deps",
    ]
    result = run_subprocess(
        cmd,
        timeout=PROBE_TIMEOUT,
        label=f"Probing task-deps for {task_dir.name} ({network})",
        env={**make_env, "LC_ALL": "C"},
        capture_output=True,
        text=True,
    )
    if result.returncode == 0:
        return False
    if result.returncode == 1:
        return True
    if result.returncode == 2 and MISSING_TASK_DEPS_RE.search(result.stderr):
        return False
    detail = result.stderr.strip() or result.stdout.strip()
    raise RuntimeError(
        f"Failed to probe task-deps for {task_dir.name} ({network}) (exit {result.returncode}): {detail}"
    )


def local_foundry_needs_lib(forge, task_dir, make_env):
    """Ask pinned forge whether task_dir/foundry.toml expects a task-local lib/ directory."""
    result = run_subprocess(
        [forge, "config", "--root", str(task_dir), "--json"],
        timeout=PROBE_TIMEOUT,
        label=f"Reading {task_dir / 'foundry.toml'}",
        cwd=task_dir,
        env=make_env,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip()
        raise ValueError(f"{task_dir / 'foundry.toml'}: invalid foundry.toml: {detail}")
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"{task_dir / 'foundry.toml'}: unexpected forge config --json output: {error}") from None
    libs = data.get("libs")
    if not isinstance(libs, list):
        return True
    norm = [posixpath.normpath(entry) for entry in libs if isinstance(entry, str)]
    return "../../lib" not in norm


def resolve_toolchain(repo, override=None):
    """Return (forge_path, extra_bin_paths) pinned to repo's mise.toml or an explicit --forge override."""
    if override:
        resolved = shutil.which(override) or override
        path = Path(resolved)
        if not path.is_file() or not os.access(path, os.X_OK):
            raise RuntimeError(f"forge binary not found or not executable: {override}")
        return str(path.resolve()), ()

    mise = shutil.which("mise") or str(Path.home() / ".local/bin/mise")
    if not (Path(mise).is_file() and os.access(mise, os.X_OK)):
        raise RuntimeError("mise not found; run 'make bootstrap-mise' (or pass --forge to use a specific binary)")
    result = run_subprocess(
        [mise, "-C", str(repo), "which", "forge"],
        timeout=PROBE_TIMEOUT,
        label="Resolving pinned forge via mise",
        capture_output=True,
        text=True,
    )
    if result.returncode != 0 or not result.stdout.strip():
        detail = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(f"mise failed to resolve pinned forge (run 'make bootstrap-mise' first): {detail}")
    bins = run_subprocess(
        [mise, "-C", str(repo), "bin-paths"],
        timeout=PROBE_TIMEOUT,
        label="Resolving mise bin-paths",
        capture_output=True,
        text=True,
    )
    if bins.returncode != 0:
        detail = bins.stderr.strip() or bins.stdout.strip()
        raise RuntimeError(f"mise failed to resolve pinned tool paths (run 'make bootstrap-mise' first): {detail}")
    extra_paths = tuple(p.strip() for p in bins.stdout.splitlines() if p.strip())
    return result.stdout.strip(), extra_paths


def make_env_for_forge(forge, extra_bin_paths=()):
    env = {k: v for k, v in os.environ.items() if not k.startswith("FOUNDRY_")}
    for var in ("TASK_NETWORK", "MAKEFLAGS", "MFLAGS", "MAKELEVEL", "MAKEOVERRIDES"):
        env.pop(var, None)
    forge_dir = str(Path(forge).parent)
    prefixes = [forge_dir, *(p for p in extra_bin_paths if p != forge_dir)]
    env["PATH"] = os.pathsep.join([*prefixes, env.get("PATH", "")])
    return env


def run_checked(cmd, error_message, *, timeout=CMD_TIMEOUT, **kwargs):
    try:
        result = subprocess.run(cmd, timeout=timeout, **kwargs)
    except subprocess.TimeoutExpired:
        print(f"::error::{error_message} (timed out after {timeout}s)", file=sys.stderr)
        return 1
    if result.returncode != 0:
        print(f"::error::{error_message}", file=sys.stderr)
    return result.returncode


class LibCache:
    """Reuse pinned base Foundry libraries and install each distinct base/contracts commit once per run."""

    def __init__(self, repo, forge, make_env, base_specs, cache_root, installed_commit=""):
        self.active_evm = repo / "active/evm"
        self.forge = forge
        self.make_env = make_env
        self.base_libs = tuple(name for name, _ in base_specs)
        self.base_specs = tuple(spec for _, spec in base_specs)
        self.cache_root = cache_root
        self.installed_commit = installed_commit
        self.base_libs_dir = None
        self.contracts_dirs = {}

    def _install(self, entry_dir, specs, expected_dirs, label):
        shutil.rmtree(entry_dir, ignore_errors=True)
        entry_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(self.active_evm / "foundry.toml", entry_dir / "foundry.toml")
        cmd = [self.forge, "install", "--no-git", *specs]
        result = run_subprocess(cmd, timeout=CMD_TIMEOUT, label=f"Installing {label}", cwd=entry_dir, env=self.make_env)
        if result.returncode != 0:
            raise RuntimeError(f"Failed to install {label}")
        missing = [name for name in expected_dirs if not (entry_dir / "lib" / name).is_dir()]
        if missing:
            raise RuntimeError(f"Failed to install {label}: missing lib directories {missing}")
        return entry_dir / "lib"

    def _ensure_base_libs(self):
        if self.base_libs_dir is not None:
            if isinstance(self.base_libs_dir, Exception):
                raise self.base_libs_dir
            return self.base_libs_dir
        installed_lib = self.active_evm / "lib"
        if self.installed_commit and all((installed_lib / name).is_dir() for name in self.base_libs):
            self.base_libs_dir = installed_lib
            return self.base_libs_dir
        try:
            self.base_libs_dir = self._install(
                self.cache_root / "base",
                self.base_specs,
                self.base_libs,
                "base Foundry dependencies",
            )
        except RuntimeError as error:
            self.base_libs_dir = error
            raise
        return self.base_libs_dir

    def _ensure_contracts(self, commit):
        if commit in self.contracts_dirs:
            cached = self.contracts_dirs[commit]
            if isinstance(cached, Exception):
                raise cached
            return cached
        if self.installed_commit and commit == self.installed_commit and (self.active_evm / "lib/contracts").is_dir():
            self.contracts_dirs[commit] = self.active_evm / "lib/contracts"
            return self.contracts_dirs[commit]
        try:
            lib_dir = self._install(
                self.cache_root / "contracts" / commit,
                (f"github.com/base/contracts@{commit}",),
                ("contracts",),
                f"base/contracts@{commit}",
            )
        except RuntimeError as error:
            self.contracts_dirs[commit] = error
            raise
        self.contracts_dirs[commit] = lib_dir / "contracts"
        return self.contracts_dirs[commit]

    def populate(self, target_lib, commit, *, copy_all):
        base_dir = self._ensure_base_libs()
        contracts_dir = self._ensure_contracts(commit)
        target_lib.mkdir(parents=True, exist_ok=True)
        for name, src in [(n, base_dir / n) for n in self.base_libs] + [("contracts", contracts_dir)]:
            if copy_all:
                shutil.copytree(src, target_lib / name, symlinks=True)
            else:
                (target_lib / name).symlink_to(src)


def check_fmt(repo, forge, make_env):
    discovered = discover_tasks(repo)
    if not discovered:
        print("No active EVM task Solidity files to format-check.")
        return 0

    active_evm = repo / "active/evm"
    shared_files, local_tasks = [], []
    for task_dir, relpaths in discovered:
        if (task_dir / "foundry.toml").is_file():
            local_tasks.append((task_dir, relpaths))
        else:
            shared_files.extend(relpaths)

    status = 0
    if shared_files:
        print(f"==> forge fmt --check ({len(shared_files)} active task Solidity file(s))", flush=True)
        status |= run_checked(
            [forge, "fmt", "--check", *shared_files],
            "Active task Solidity formatting check failed. Run 'forge fmt' on the failing file(s) in active/evm.",
            cwd=active_evm,
            env=make_env,
        )

    for task_dir, relpaths in local_tasks:
        task_rel = [Path(p).relative_to(Path("tasks") / task_dir.name).as_posix() for p in relpaths]
        print(f"==> forge fmt --check ({len(task_rel)} file(s) in {task_dir.name})", flush=True)
        status |= run_checked(
            [forge, "fmt", "--check", *task_rel],
            f"Active task Solidity formatting check failed for {task_dir.name}. Run 'forge fmt' in {task_dir.relative_to(repo)}.",
            cwd=task_dir,
            env=make_env,
        )
    return 1 if status else 0


def build_one_task(
    repo,
    forge,
    make_env,
    lib_cache,
    task_dir,
    sol_files,
    commit,
    group_networks,
    task_deps_network,
    has_local_foundry,
):
    active_evm = repo / "active/evm"
    label = f"{task_dir.name} ({', '.join(group_networks)})"
    print(
        f"==> Compiling {len(sol_files)} active task Solidity file(s) for {label} against base/contracts@{commit}",
        flush=True,
    )
    for path in sol_files:
        print(f"    {path}", flush=True)

    with tempfile.TemporaryDirectory(prefix="active-evm-build-") as tmp_name:
        tmp = Path(tmp_name)
        shutil.copy2(active_evm / "foundry.toml", tmp / "foundry.toml")
        # Solc resolves symlinks inside ../../lib/ and ../../script/ to their target paths and rejects
        # relative imports there as outside Forge's allowed directories; copy both for local foundry.toml.
        if (active_evm / "script").is_dir():
            if has_local_foundry:
                shutil.copytree(active_evm / "script", tmp / "script", symlinks=True)
            else:
                (tmp / "script").symlink_to(active_evm / "script")
        lib_cache.populate(tmp / "lib", commit, copy_all=task_deps_network is not None or has_local_foundry)

        if task_deps_network is not None:
            print(f"==> Running make task-deps for {task_dir.name} (TASK_NETWORK={task_deps_network})", flush=True)
            cmd = [
                "make",
                "-C",
                str(task_dir),
                "task-deps",
                f"PROJECT_DIR={tmp}",
                f"BASE_CONTRACTS_COMMIT={commit}",
                f"TASK_NETWORK={task_deps_network}",
                "MISE_EXEC=",
            ]
            rc = run_checked(cmd, f"Failed to run task-deps for {label} (base/contracts@{commit}).", env=make_env)
            if rc != 0:
                return rc

        if has_local_foundry:
            local_sol_files = [Path(p).relative_to(Path("tasks") / task_dir.name).as_posix() for p in sol_files]
            tmp_task_dir = tmp / "tasks" / task_dir.name
            tmp_task_dir.mkdir(parents=True)
            shutil.copy2(task_dir / "foundry.toml", tmp_task_dir / "foundry.toml")
            for entry in task_dir.iterdir():
                if entry.name not in LOCAL_FOUNDRY_SKIP:
                    (tmp_task_dir / entry.name).symlink_to(entry)
            if local_foundry_needs_lib(forge, task_dir, make_env):
                (tmp_task_dir / "lib").symlink_to(tmp / "lib")

            rc = run_checked(
                [
                    forge,
                    "build",
                    "--out",
                    str(tmp / "_local_out"),
                    "--cache-path",
                    str(tmp / "_local_cache"),
                    *local_sol_files,
                ],
                f"Active task Solidity compilation failed for {label} (base/contracts@{commit}).",
                cwd=tmp_task_dir,
                env=make_env,
            )
        else:
            (tmp / "tasks").mkdir()
            (tmp / "tasks" / task_dir.name).symlink_to(task_dir)
            rc = run_checked(
                [forge, "build", *sol_files],
                f"Active task Solidity compilation failed for {label} (base/contracts@{commit}).",
                cwd=tmp,
                env=make_env,
            )

        if rc != 0 and task_deps_network is None and (task_dir / "Makefile").is_file():
            print(
                f"Hint: if {task_dir.relative_to(repo)} needs extra libraries or lib/ patches, "
                "attach them to 'task-deps:' in its Makefile so CI can run them in isolation.",
                file=sys.stderr,
            )
        return rc


def build_tasks(repo, forge, make_env, installed_commit=""):
    installed = validate_commit(installed_commit.strip(), "--installed-commit") if installed_commit.strip() else ""

    discovered = discover_tasks(repo)
    if not discovered:
        print("No active EVM task Solidity files to compile.")
        return 0

    base_specs = load_base_forge_deps(repo, make_env)
    status = 0
    with (
        tempfile.TemporaryDirectory(prefix="active-evm-cache-") as cache_name,
        tempfile.TemporaryDirectory(prefix="active-evm-probe-") as probe_name,
    ):
        lib_cache = LibCache(repo, forge, make_env, base_specs, Path(cache_name), installed_commit=installed)
        probe_dir = Path(probe_name)

        for task_dir, sol_files in discovered:
            has_local_foundry = (task_dir / "foundry.toml").is_file()
            try:
                commits = resolve_task_commits(task_dir)
            except (OSError, RuntimeError, ValueError) as error:
                print(f"::error::{error}", file=sys.stderr)
                status = 1
                continue
            if not commits:
                print(f"Skipped {task_dir.name}: all networks EXECUTED or CANCELED", flush=True)
                continue
            for commit, networks in commits:
                try:
                    custom_networks = [n for n in networks if has_task_deps(task_dir, probe_dir, commit, n, make_env)]
                    if custom_networks:
                        # A task compiles all its Solidity files together, so when some networks on a
                        # commit need task-deps (e.g. extra libraries for a mainnet-only script), plain
                        # sibling networks on that commit are skipped instead of failing on those files.
                        plain_networks = [n for n in networks if n not in custom_networks]
                        if plain_networks:
                            print(
                                f"Skipping {task_dir.name} plain sibling network(s) {', '.join(plain_networks)} "
                                f"on base/contracts@{commit}; covered via task-deps network(s) {', '.join(custom_networks)}",
                                flush=True,
                            )
                        for network in custom_networks:
                            status |= build_one_task(
                                repo,
                                forge,
                                make_env,
                                lib_cache,
                                task_dir,
                                sol_files,
                                commit,
                                [network],
                                network,
                                has_local_foundry,
                            )
                    else:
                        status |= build_one_task(
                            repo,
                            forge,
                            make_env,
                            lib_cache,
                            task_dir,
                            sol_files,
                            commit,
                            networks,
                            None,
                            has_local_foundry,
                        )
                except (OSError, RuntimeError, ValueError) as error:
                    print(f"::error::{error}", file=sys.stderr)
                    status = 1
    return 1 if status else 0


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name in ("fmt", "build", "check"):
        sub = subparsers.add_parser(name)
        sub.add_argument("--repo", default=str(REPO_ROOT_DEFAULT), help="Repository root path")
        sub.add_argument("--forge", default=None, help="Path to forge binary")
        if name in ("build", "check"):
            sub.add_argument("--installed-commit", default="")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    repo = Path(args.repo).resolve()
    try:
        forge, extra_bin_paths = resolve_toolchain(repo, args.forge)
        make_env = make_env_for_forge(forge, extra_bin_paths=extra_bin_paths)
        if args.command == "fmt":
            return check_fmt(repo, forge, make_env)
        if args.command == "build":
            return build_tasks(repo, forge, make_env, installed_commit=args.installed_commit)
        return check_fmt(repo, forge, make_env) or build_tasks(
            repo, forge, make_env, installed_commit=args.installed_commit
        )
    except (OSError, RuntimeError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
