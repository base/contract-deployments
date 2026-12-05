#!/usr/bin/env python3
"""Format-check and compile Solidity files under active/evm/tasks/."""

import argparse
from collections import defaultdict
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ENV_COMMIT_RE = re.compile(r"^(?:export\s+)?BASE_CONTRACTS_COMMIT\s*[:?]?=\s*(.*)$")
VALID_COMMIT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*\Z")
ISOLATED_SKIP_ENTRIES = frozenset({"foundry.toml", "out", "cache", "broadcast", "records", "lib"})
DEPS_OVERRIDE_MAKEFILE = (
    ".PHONY: deps bootstrap-mise install-eip712sign clean-lib forge-deps\n"
    "deps:\n"
    "bootstrap-mise:\n"
    "\t@:\n"
    "install-eip712sign:\n"
    "\t@:\n"
    "clean-lib:\n"
    "\t@:\n"
    "forge-deps:\n"
    "\t@:\n"
)


def parse_contracts_commit(env_path, *, top_level_only=False):
    """Return BASE_CONTRACTS_COMMIT from a task .env or Makefile, or None if unset/empty."""
    commit = None
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        if top_level_only and raw_line[:1].isspace():
            continue
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        match = ENV_COMMIT_RE.match(line)
        if not match:
            continue
        value = match.group(1).strip()
        if value and value[0] in ("'", '"'):
            quote = value[0]
            end = value.find(quote, 1)
            if end == -1:
                raise ValueError(f"{env_path}: unterminated quote in BASE_CONTRACTS_COMMIT")
            trailing = value[end + 1:].strip()
            if trailing and not trailing.startswith("#"):
                raise ValueError(f"{env_path}: unexpected trailing text in BASE_CONTRACTS_COMMIT")
            value = value[1:end].strip()
        else:
            value = value.split("#", 1)[0].strip()
        commit = value or None
    return commit


def validate_commit(commit, source):
    if not VALID_COMMIT_RE.fullmatch(commit):
        raise ValueError(f"{source}: invalid BASE_CONTRACTS_COMMIT {commit!r}")
    return commit


def task_sol_files(repo, subdirs=("script",)):
    """Return sorted active task Solidity files under subdirs as [(task_dir, [relpaths...])]."""
    active_evm = repo / "active/evm"
    tasks_dir = active_evm / "tasks"
    if not tasks_dir.is_dir():
        return []
    discovered = []
    for task_dir in sorted(p for p in tasks_dir.iterdir() if p.is_dir()):
        files = []
        for subdir_name in subdirs:
            subdir = task_dir / subdir_name
            if subdir.is_dir():
                files.extend(
                    p.relative_to(active_evm).as_posix()
                    for p in subdir.rglob("*.sol")
                    if p.is_file()
                )
        if files:
            discovered.append((task_dir, sorted(files)))
    return discovered


def task_scripts(repo):
    """Return sorted active task Solidity scripts as [(task_dir, [relpaths...])]."""
    return task_sol_files(repo, subdirs=("script",))


def normalize_deps_plan(output):
    """Return non-trivial recipe lines from dry-run `make -s -n ... deps` output."""
    lines = [
        line.strip()
        for line in output.splitlines()
        if line.strip() not in ("", ":", "@:")
    ]
    return "\n".join(lines)


def probe_task_extra_deps(task_dir, override_mk, probe_project_dir, commit, network, forge_env):
    """Probe effective extra `deps` recipe lines for task_dir using a stubbed override makefile."""
    cmd = [
        "make",
        "-s",
        "-n",
        "--no-print-directory",
        "-C",
        str(task_dir),
        "-f",
        "Makefile",
        "-f",
        str(override_mk),
        "deps",
        f"PROJECT_DIR={probe_project_dir}",
        f"BASE_CONTRACTS_COMMIT={commit}",
        "MISE_EXEC=",
    ]
    if network:
        cmd.append(f"TASK_NETWORK={network}")
    result = subprocess.run(cmd, env=forge_env, capture_output=True, text=True)
    if result.returncode != 0:
        target_desc = f"{task_dir.name} ({network})" if network else task_dir.name
        detail = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(
            f"Failed to probe Makefile deps for {target_desc} (exit {result.returncode}): {detail}"
        )
    return normalize_deps_plan(result.stdout)


def resolve_task_commits(task_dir, default=""):
    """Return sorted [(commit, networks)] pairs for a task."""
    default = default.strip()
    if default:
        validate_commit(default, "default BASE_CONTRACTS_COMMIT")

    config_dir = task_dir / "config"
    env_files = (
        sorted(p for p in config_dir.glob("*/.env") if p.is_file())
        if config_dir.is_dir()
        else []
    )
    makefile = task_dir / "Makefile"
    makefile_commit = None
    makefile_checked = False

    def fallback_commit():
        nonlocal makefile_commit, makefile_checked
        if not makefile_checked:
            makefile_checked = True
            if makefile.is_file():
                pinned = parse_contracts_commit(makefile, top_level_only=True)
                if pinned:
                    makefile_commit = validate_commit(pinned, makefile)
        return makefile_commit or default or None

    commit_networks = defaultdict(set)
    if not env_files:
        commit = fallback_commit()
        if not commit:
            raise ValueError(
                f"{task_dir.name}: no config/*/.env found and no default BASE_CONTRACTS_COMMIT set"
            )
        commit_networks[commit] = set()
    else:
        for env_file in env_files:
            network = env_file.parent.name
            pinned = parse_contracts_commit(env_file)
            if pinned:
                commit = validate_commit(pinned, env_file)
            else:
                commit = fallback_commit()
                if not commit:
                    raise ValueError(
                        f"{env_file}: BASE_CONTRACTS_COMMIT is unset and no default BASE_CONTRACTS_COMMIT set"
                    )
            commit_networks[commit].add(network)

    return [(commit, sorted(networks)) for commit, networks in sorted(commit_networks.items())]


def resolve_forge(repo, override=None):
    if override:
        resolved = shutil.which(override) or override
        if not Path(resolved).is_file():
            raise RuntimeError(f"forge binary not found: {override}")
        return str(Path(resolved).resolve())

    mise = shutil.which("mise")
    if not mise:
        candidate = Path.home() / ".local/bin/mise"
        if candidate.is_file() and os.access(candidate, os.X_OK):
            mise = str(candidate)
    if mise:
        result = subprocess.run(
            [mise, "-C", str(repo), "which", "forge"],
            capture_output=True,
            text=True,
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()

    forge = shutil.which("forge")
    if forge:
        return forge
    raise RuntimeError("forge not found on PATH or via mise")


def check_fmt(repo, forge):
    files = [path for _, paths in task_sol_files(repo, subdirs=("script", "test")) for path in paths]
    if not files:
        print("No active EVM task Solidity scripts or tests to format-check.")
        return 0
    active_evm = repo / "active/evm"
    print(f"==> forge fmt --check ({len(files)} active task Solidity file(s))", flush=True)
    result = subprocess.run([forge, "fmt", "--check", *files], cwd=active_evm)
    if result.returncode != 0:
        print(
            "::error::Active task Solidity formatting check failed. "
            "Run 'forge fmt' on the failing file(s) in active/evm.",
            file=sys.stderr,
        )
    return result.returncode


def run_forge_deps(repo, tmp, commit, forge_env):
    deps = subprocess.run(
        [
            "make",
            "-C",
            str(repo),
            "forge-deps",
            f"PROJECT_DIR={tmp}",
            f"BASE_CONTRACTS_COMMIT={commit}",
            "MISE_EXEC=",
        ],
        env=forge_env,
    )
    if deps.returncode != 0:
        print(
            f"::error::Failed to install dependencies for base/contracts@{commit}.",
            file=sys.stderr,
        )
    return deps.returncode


def build_isolated_task(
    repo,
    forge,
    forge_env,
    override_mk,
    task_dir,
    scripts,
    commit,
    network,
    run_extra_deps,
    has_local_foundry,
):
    active_evm = repo / "active/evm"
    net_desc = f" ({network})" if network else ""
    print(
        f"==> Compiling {len(scripts)} active task script(s) for {task_dir.name}{net_desc} "
        f"in isolated workspace against base/contracts@{commit}",
        flush=True,
    )
    for path in scripts:
        print(f"    {path}", flush=True)

    with tempfile.TemporaryDirectory(prefix="active-evm-build-") as tmp_name:
        tmp = Path(tmp_name)
        shutil.copy2(active_evm / "foundry.toml", tmp / "foundry.toml")
        if (active_evm / "script").is_dir():
            (tmp / "script").symlink_to(active_evm / "script")

        rc = run_forge_deps(repo, tmp, commit, forge_env)
        if rc != 0:
            return rc

        if run_extra_deps:
            print(f"==> Running make deps for {task_dir.name}{net_desc}", flush=True)
            cmd = [
                "make",
                "-C",
                str(task_dir),
                "-f",
                "Makefile",
                "-f",
                str(override_mk),
                "deps",
                f"PROJECT_DIR={tmp}",
                f"BASE_CONTRACTS_COMMIT={commit}",
                "MISE_EXEC=",
            ]
            if network:
                cmd.append(f"TASK_NETWORK={network}")
            step = subprocess.run(cmd, env=forge_env)
            if step.returncode != 0:
                print(
                    f"::error::Failed to run deps for {task_dir.name}{net_desc} (base/contracts@{commit}).",
                    file=sys.stderr,
                )
                return step.returncode

        if has_local_foundry:
            tmp_task_dir = tmp / "tasks" / task_dir.name
            tmp_task_dir.mkdir(parents=True)
            shutil.copy2(task_dir / "foundry.toml", tmp_task_dir / "foundry.toml")
            for entry in task_dir.iterdir():
                if entry.name in ISOLATED_SKIP_ENTRIES:
                    continue
                (tmp_task_dir / entry.name).symlink_to(entry)
            (tmp_task_dir / "lib").symlink_to(tmp / "lib")
            task_rel_scripts = [
                Path(path).relative_to(Path("tasks") / task_dir.name).as_posix()
                for path in scripts
            ]
            result = subprocess.run([forge, "build", *task_rel_scripts], cwd=tmp_task_dir)
        else:
            (tmp / "tasks").symlink_to(active_evm / "tasks")
            result = subprocess.run([forge, "build", *scripts], cwd=tmp)

        if result.returncode != 0:
            print(
                f"::error::Active task Solidity compilation failed for {task_dir.name}{net_desc} (base/contracts@{commit}).",
                file=sys.stderr,
            )
            return result.returncode
    return 0


def build_tasks(repo, forge, default_commit="", installed_commit=""):
    default = default_commit.strip()
    if default:
        validate_commit(default, "default BASE_CONTRACTS_COMMIT")
    installed = installed_commit.strip()
    if installed:
        validate_commit(installed, "--installed-commit")

    discovered = task_scripts(repo)
    if not discovered:
        print("No active EVM task Solidity scripts to compile.")
        return 0

    active_evm = repo / "active/evm"
    forge_env = os.environ.copy()
    for var in ("TASK_NETWORK", "MAKEFLAGS", "MFLAGS", "MAKELEVEL"):
        forge_env.pop(var, None)
    forge_dir = str(Path(forge).parent)
    forge_env["PATH"] = f"{forge_dir}{os.pathsep}{forge_env.get('PATH', '')}"

    with tempfile.TemporaryDirectory(prefix="active-evm-make-") as make_tmp_name:
        make_tmp = Path(make_tmp_name)
        override_mk = make_tmp / "deps-override.mk"
        override_mk.write_text(DEPS_OVERRIDE_MAKEFILE, encoding="utf-8")
        probe_project_dir = make_tmp / "project"

        standard_groups = defaultdict(list)
        isolated_builds = []
        for task_dir, scripts in discovered:
            has_local_foundry = (task_dir / "foundry.toml").is_file()
            has_makefile = (task_dir / "Makefile").is_file()
            commits = resolve_task_commits(task_dir, default=default)

            commit_plans = []
            has_extra_deps = False
            for commit, networks in commits:
                non_empty_networks = []
                if has_makefile:
                    seen_plans = set()
                    for network in networks or [None]:
                        plan = probe_task_extra_deps(
                            task_dir,
                            override_mk,
                            probe_project_dir,
                            commit,
                            network,
                            forge_env,
                        )
                        if plan and plan not in seen_plans:
                            seen_plans.add(plan)
                            non_empty_networks.append(network)
                if non_empty_networks:
                    has_extra_deps = True
                commit_plans.append((commit, non_empty_networks))

            if has_extra_deps or has_local_foundry:
                for commit, non_empty_networks in commit_plans:
                    if non_empty_networks:
                        for network in non_empty_networks:
                            isolated_builds.append(
                                (task_dir, scripts, commit, network, True, has_local_foundry)
                            )
                    else:
                        isolated_builds.append(
                            (task_dir, scripts, commit, None, False, has_local_foundry)
                        )
            else:
                for commit, _ in commits:
                    standard_groups[commit].extend(scripts)

        ordered_commits = sorted(standard_groups, key=lambda c: (c != installed, c))
        for commit in ordered_commits:
            files = sorted(set(standard_groups[commit]))
            print(f"==> Compiling {len(files)} active task script(s) against base/contracts@{commit}", flush=True)
            for path in files:
                print(f"    {path}", flush=True)

            if installed and commit == installed and (active_evm / "lib/contracts").is_dir():
                result = subprocess.run([forge, "build", *files], cwd=active_evm)
            else:
                with tempfile.TemporaryDirectory(prefix="active-evm-build-") as tmp_name:
                    tmp = Path(tmp_name)
                    shutil.copy2(active_evm / "foundry.toml", tmp / "foundry.toml")
                    (tmp / "tasks").symlink_to(active_evm / "tasks")
                    if (active_evm / "script").is_dir():
                        (tmp / "script").symlink_to(active_evm / "script")

                    rc = run_forge_deps(repo, tmp, commit, forge_env)
                    if rc != 0:
                        return rc
                    result = subprocess.run([forge, "build", *files], cwd=tmp)

            if result.returncode != 0:
                print(
                    f"::error::Active task Solidity compilation failed for base/contracts@{commit}.",
                    file=sys.stderr,
                )
                return result.returncode

        for task_dir, scripts, commit, network, run_extra_deps, has_local_foundry in isolated_builds:
            rc = build_isolated_task(
                repo,
                forge,
                forge_env,
                override_mk,
                task_dir,
                scripts,
                commit,
                network,
                run_extra_deps,
                has_local_foundry,
            )
            if rc != 0:
                return rc

    return 0


def parse_args(argv=None):
    default_repo = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(
        description="Format-check and compile Solidity files under active/evm/tasks/."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    for name in ("fmt", "build", "check"):
        sub = subparsers.add_parser(name)
        sub.add_argument("--repo", default=str(default_repo), help="Repository root path")
        sub.add_argument("--forge", default=None, help="Path to forge binary")
        if name in ("build", "check"):
            sub.add_argument(
                "--default-commit",
                default=os.environ.get("BASE_CONTRACTS_COMMIT", ""),
                help="Fallback BASE_CONTRACTS_COMMIT when a task .env does not pin one",
            )
            sub.add_argument(
                "--installed-commit",
                default="",
                help="BASE_CONTRACTS_COMMIT already installed in active/evm/lib/contracts",
            )
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    repo = Path(args.repo).resolve()
    try:
        forge = resolve_forge(repo, args.forge)
        if args.command == "fmt":
            return check_fmt(repo, forge)
        if args.command == "build":
            return build_tasks(
                repo,
                forge,
                default_commit=args.default_commit,
                installed_commit=args.installed_commit,
            )
        rc = check_fmt(repo, forge)
        if rc != 0:
            return rc
        return build_tasks(
            repo,
            forge,
            default_commit=args.default_commit,
            installed_commit=args.installed_commit,
        )
    except (OSError, RuntimeError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
