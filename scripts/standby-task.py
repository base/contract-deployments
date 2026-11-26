#!/usr/bin/env python3
import argparse
import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

IDENTIFIER = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*\Z")
INVOCATION_DIRS = {"config", "records", "signatures"}
INVOCATION_FILES = {"status.json"}

spec = importlib.util.spec_from_file_location("task_status", Path(__file__).with_name("task-status.py"))
status = importlib.util.module_from_spec(spec)
spec.loader.exec_module(status)


def identifier(value, label):
    if not IDENTIFIER.fullmatch(value):
        raise ValueError(f"invalid {label}: {value}")
    return value


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args])


def files(directory):
    result = {}
    for path in directory.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"symlink not allowed: {path}")
        if path.is_file():
            result[path.relative_to(directory).as_posix()] = path.read_bytes()
    return result


def inputs(path):
    result = {}
    for line in path.read_text().splitlines():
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


def check_delay(repo, task, network):
    identifier(task.name, "task identifier")
    identifier(network, "network identifier")
    config = task / "config" / network
    if os.path.lexists(config / "network.env"):
        raise ValueError("network.env is reserved for the archive snapshot")
    values = inputs(config / ".env")
    if "RECORD_STATE_DIFF" in values:
        raise ValueError("RECORD_STATE_DIFF is injected by the signer tool, not a task input")
    for key in ("UPGRADE_ID", "EXPECTED_CURRENT_TIMESTAMP", "NEW_TIMESTAMP"):
        value = values.get(key, "")
        if not re.fullmatch(r"0|[1-9][0-9]*", value):
            raise ValueError(f"invalid {key}")
        limit = (1 << (256 if key == "UPGRADE_ID" else 64)) - 1
        if int(value) > limit:
            raise ValueError(f"invalid {key}: overflow")
    if int(values["NEW_TIMESTAMP"]) <= int(values["EXPECTED_CURRENT_TIMESTAMP"]):
        raise ValueError("NEW_TIMESTAMP must be later than EXPECTED_CURRENT_TIMESTAMP")
    if not re.fullmatch(r"[0-9a-f]{40}", values.get("BASE_CONTRACTS_COMMIT", "")):
        raise ValueError("invalid BASE_CONTRACTS_COMMIT")
    if not (config / "README.md").is_file():
        raise ValueError("missing signer README")
    network_env = repo / "config" / f"{network}.env"
    if not network_env.is_file():
        raise ValueError("missing global network configuration")
    print(f"Prepared {task.name}/config/{network}; canonical files are unchanged")


def check_verifier(repo, task, network):
    identifier(task.name, "task identifier")
    identifier(network, "network identifier")
    config = task / "config" / network
    if os.path.lexists(config / "network.env"):
        raise ValueError("network.env is reserved for the archive snapshot")
    values = inputs(config / ".env")
    if "RECORD_STATE_DIFF" in values:
        raise ValueError("RECORD_STATE_DIFF is injected by the signer tool, not a task input")
    if values.get("BASE_CONTRACTS_COMMIT") != "8c21f6d08a36b4059ae2bb8938f1e7e758a0e962":
        raise ValueError("unsupported BASE_CONTRACTS_COMMIT; requires AggregateVerifier 0.3.0 at the reviewed pin")
    game_type = values.get("GAME_TYPE", "")
    if not re.fullmatch(r"0|[1-9][0-9]*", game_type) or int(game_type) >= 1 << 32:
        raise ValueError("invalid GAME_TYPE")
    fields = {"CURRENT_AGGREGATE_VERIFIER": 40, **{
        f"AGGREGATE_VERIFIER_{name}_HASH": 64 for name in ("TEE_IMAGE", "ZK_RANGE", "ZK_AGGREGATE")
    }}
    for key, length in fields.items():
        value = values.get(key, "")
        if not re.fullmatch(rf"0x[0-9a-fA-F]{{{length}}}", value) or int(value, 16) == 0:
            raise ValueError(f"invalid {key}: expected a nonzero {length // 2}-byte hex value")
    unknown = values.keys() - fields.keys() - {"BASE_CONTRACTS_COMMIT", "GAME_TYPE"}
    if unknown:
        raise ValueError(f"unexpected task inputs: {', '.join(sorted(unknown))}")
    if not (config / "README.md").is_file():
        raise ValueError("missing signer README")
    if not (repo / "config" / f"{network}.env").is_file():
        raise ValueError("missing global network configuration")
    print(f"Prepared {task.name}/config/{network}; canonical files are unchanged")


RELEASE_DIRECTORY_CONTRACTS_COMMIT = "385f21a41f277d287db92fffe88dca41299162ea"
RELEASE_DIRECTORY_CONTRACT_DIGESTS = {
    "interfaces/L1/IOptimismPortal2.sol": "47f69ad7f180be0aa8acb6d2bcedaa5e040154a481184901130e61ec27730d28",
    "interfaces/L1/IProxyAdminOwnedBase.sol": "3d862e717aca83b47daf8f75c4fe60ae3bb47e7e4ded595460a678a05419406e",
    "interfaces/L1/IResourceMetering.sol": "33d1370dfac9bedcbe7920e413553605204498aa0fd6260c9a4e2d1426f4695c",
    "interfaces/L1/ISuperchainConfig.sol": "a81ad852812975d9280ed54df535ddd3b0862e00b4a53e6db0cc8a8e8fb7b541",
    "interfaces/L1/ISystemConfig.sol": "f21d53dafef823cfbadd1d7f698b242f0e4c9b7fab5148e09ab6a598062d3ce1",
    "interfaces/L1/proofs/IAnchorStateRegistry.sol": "b6ebe71d5b8bd27fc64b3487bef4893c2cf396b6eca6f40c383c5b7b64416095",
    "interfaces/L1/proofs/IDisputeGame.sol": "c75ac70c4f2505db3088927cf64d364fa9de35e226c164200ebd52d888d5f779",
    "interfaces/L1/proofs/IDisputeGameFactory.sol": "a7df3aec1a640ff77187d8459b678e98c82322280dfd5fddb3ab75333ce06d29",
    "interfaces/L1/proofs/IInitializable.sol": "0d19fb1d995fc4f9b12991b2faff33be330a5b2b014c4b208e9a9a6bc81bbbbc",
    "interfaces/legacy/IAddressManager.sol": "5c58f940752abb1441f1b2f58b524641ebea878d0d613de528d7c23ecd15ab39",
    "interfaces/universal/ICBMulticall.sol": "6f404a7d1e4955e414143b219fec1cf1a74ac8b88e9a5e0bffc990778909355d",
    "interfaces/universal/IOwnable.sol": "92defc25cc4def07682383d297ae43c74ec3f5b234a82ad4669dc5d011c618c7",
    "interfaces/universal/IProxyAdmin.sol": "3e6135cfbb9c075bddc38130c352f81a323fd7a6a92ee9a32e28a0aed50b5e4a",
    "interfaces/universal/IReinitializableBase.sol": "f0cba9cf3d6a10047dc99daeeb8da902d29cb74d44e89dd1b573c9d4e42c4094",
    "scripts/universal/IGnosisSafe.sol": "2b8acb96d438c47bb2b6fa278c1fae1dfab0dc16b735b7b3c26e96f8562353e3",
    "scripts/universal/MultisigScript.sol": "6b4a58d66b8747a912800d9dca3a5468f1242a28577dabad62d2ca7351ff0ba7",
    "scripts/universal/Signatures.sol": "d57e61f6cb7cee09488894c8366c36db431497c0cea38b9e0665baaf578d2fec",
    "scripts/universal/Simulation.sol": "b044bf22b5323e2d659921022ad63850aea905820983296114e6bc7585f40b40",
    "scripts/universal/StateDiff.sol": "648c054b04878fe2966acfdb157adde6a23a64aefa90d5511421c56aaa616bde",
    "snapshots/semver-lock.json": "c65f5455a3803f0be3273c9d9795ae636ea1d333c44cd288c43ca843cd3f6fce",
    "src/libraries/Bytes.sol": "c766c5343b32068e893f81d2f5dbe8e7c48bb8680d1c9b5e1368c74538500cf1",
    "src/libraries/Types.sol": "100f2f7f3183837fe114f26b24c41fc8c50786d274699bd1330796fc97e93bd9",
    "src/libraries/bridge/LibUDT.sol": "85ceabfb7af9f5b920e76fe4cb8428785791718c3951b9c471b8c4c62c07e526",
    "src/libraries/bridge/Types.sol": "4eb797c1d00d7422809ff0c1805c9fa8a4482090e58fa7d877880fe3117614e2",
    "src/vendor/AddressAliasHelper.sol": "5e50ac377582ca57313e14676ddb32665726e7f331f6e908158c728655798e2e",
}


def _check_hex_value(values, key, hex_len, allow_zero=False):
    value = values.get(key, "")
    if not re.fullmatch(rf"0x[0-9a-fA-F]{{{hex_len}}}", value):
        raise ValueError(f"invalid {key}: expected a {hex_len // 2}-byte hex value")
    if not allow_zero and int(value, 16) == 0:
        raise ValueError(f"invalid {key}: expected a nonzero {hex_len // 2}-byte hex value")
    return value


def _check_release_directory_common(repo, task, network, required_keys, contracts_commit=None):
    identifier(task.name, "task identifier")
    identifier(network, "network identifier")
    config = task / "config" / network
    if os.path.lexists(config / "network.env"):
        raise ValueError("network.env is reserved for the archive snapshot")
    values = inputs(config / ".env")
    if "RECORD_STATE_DIFF" in values:
        raise ValueError("RECORD_STATE_DIFF is injected by the signer tool, not a task input")
    if values.get("BASE_CONTRACTS_COMMIT") != RELEASE_DIRECTORY_CONTRACTS_COMMIT or (
        contracts_commit is not None and contracts_commit != RELEASE_DIRECTORY_CONTRACTS_COMMIT
    ):
        raise ValueError(
            "unsupported BASE_CONTRACTS_COMMIT; requires the reviewed base/contracts pin "
            f"{RELEASE_DIRECTORY_CONTRACTS_COMMIT}"
        )
    _check_hex_value(values, "RELEASE_DIRECTORY", 40, allow_zero=False)
    if "SAFE_NONCE" in values:
        nonce = values["SAFE_NONCE"]
        if not re.fullmatch(r"0|[1-9][0-9]*", nonce) or int(nonce) >= 1 << 256:
            raise ValueError("invalid SAFE_NONCE")
    allowed = set(required_keys) | {"BASE_CONTRACTS_COMMIT", "RELEASE_DIRECTORY", "SAFE_NONCE"}
    unknown = values.keys() - allowed
    if unknown:
        raise ValueError(f"unexpected task inputs: {', '.join(sorted(unknown))}")
    if not (config / "README.md").is_file():
        raise ValueError("missing signer README")
    if not (repo / "config" / f"{network}.env").is_file():
        raise ValueError("missing global network configuration")
    return values


def check_release_directory_register(repo, task, network, contracts_commit=None):
    values = _check_release_directory_common(
        repo,
        task,
        network,
        ("RELEASE_TARGET", "RELEASE_RUNTIME_CODE_HASH", "ACTIVATION_TIME"),
        contracts_commit=contracts_commit,
    )
    _check_hex_value(values, "RELEASE_TARGET", 40, allow_zero=False)
    _check_hex_value(values, "RELEASE_RUNTIME_CODE_HASH", 64, allow_zero=False)
    activation = values.get("ACTIVATION_TIME", "")
    if not re.fullmatch(r"[1-9][0-9]*", activation) or int(activation) >= 1 << 64:
        raise ValueError("invalid ACTIVATION_TIME")
    print(f"Prepared {task.name}/config/{network}; canonical files are unchanged")


def check_release_directory_disable(repo, task, network, contracts_commit=None):
    values = _check_release_directory_common(
        repo, task, network, ("RELEASE_TARGET",), contracts_commit=contracts_commit
    )
    _check_hex_value(values, "RELEASE_TARGET", 40, allow_zero=False)
    print(f"Prepared {task.name}/config/{network}; canonical files are unchanged")



def check_release_directory_deps(project):
    contracts_dir = project / "lib" / "contracts"
    if not contracts_dir.is_dir():
        raise ValueError(
            f"missing base/contracts checkout at {contracts_dir}; run make TASK_NETWORK=<network> deps"
        )
    if (contracts_dir / ".git").exists():
        try:
            head = git(contracts_dir, "rev-parse", "HEAD").decode().strip()
            dirty = git(contracts_dir, "status", "--porcelain").decode().strip()
        except subprocess.CalledProcessError:
            raise ValueError(f"cannot verify base/contracts git checkout at {contracts_dir}") from None
        if head != RELEASE_DIRECTORY_CONTRACTS_COMMIT:
            raise ValueError(
                f"stale base/contracts checkout at {contracts_dir}: found {head}, "
                f"expected reviewed pin {RELEASE_DIRECTORY_CONTRACTS_COMMIT}; run make TASK_NETWORK=<network> deps"
            )
        if dirty:
            raise ValueError(
                f"dirty base/contracts checkout at {contracts_dir}; run make TASK_NETWORK=<network> deps"
            )
    for rel, expected_digest in RELEASE_DIRECTORY_CONTRACT_DIGESTS.items():
        path = contracts_dir / rel
        if not path.is_file():
            raise ValueError(
                f"incomplete base/contracts checkout at {contracts_dir}: missing {rel}; "
                "run make TASK_NETWORK=<network> deps"
            )
        actual_digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if actual_digest != expected_digest:
            raise ValueError(
                f"base/contracts file {rel} does not match reviewed pin {RELEASE_DIRECTORY_CONTRACTS_COMMIT}; "
                "run make TASK_NETWORK=<network> deps"
            )


def archive(repo, task, network, date):
    identifier(task.name, "task identifier")
    identifier(network, "network identifier")
    try:
        if datetime.date.fromisoformat(date).isoformat() != date:
            raise ValueError()
    except ValueError:
        raise ValueError(f"invalid task date: {date}") from None
    if task != repo / "standby/evm/tasks" / task.name:
        raise ValueError("task must be a canonical standby task")
    all_files = files(task)
    invocation_paths = INVOCATION_DIRS | INVOCATION_FILES
    canonical = {name: data for name, data in all_files.items() if name.split("/")[0] not in invocation_paths}
    relative_task = task.relative_to(repo).as_posix()
    try:
        names = git(repo, "ls-tree", "-r", "--name-only", "refs/remotes/origin/main", "--", relative_task).decode().splitlines()
        main = {
            name[len(relative_task) + 1:]: git(repo, "show", f"refs/remotes/origin/main:{name}")
            for name in names
            if name[len(relative_task) + 1:].split("/")[0] not in invocation_paths
        }
    except subprocess.CalledProcessError:
        raise ValueError("cannot read origin/main; fetch main before archiving") from None
    if not main or canonical != main:
        raise ValueError("canonical standby files differ from main")
    configs = task / "config"
    if not (configs / network).is_dir():
        raise ValueError("selected network invocation does not exist")
    networks = []
    for config in configs.iterdir():
        identifier(config.name, "network identifier")
        if not config.is_dir():
            raise ValueError(f"unexpected config artifact: {config}")
        networks.append(config.name)
    data, errors = status.check_task(task, "standby")
    if errors:
        raise ValueError("invocation status is not finalized:\n" + "\n".join(errors))
    for selected, entry in data["networks"].items():
        if entry["step"] not in ("executed", "canceled"):
            raise ValueError(f"network {selected} is not finalized; set status.json step to executed or canceled")
    signatures = task / "signatures"
    if signatures.exists() and any(path.name not in networks for path in signatures.iterdir()):
        raise ValueError("signatures must belong to a configured network")
    destination = repo / "archive/evm" / f"{date}-{task.name}"
    if os.path.lexists(destination):
        raise ValueError(f"archive destination already exists: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".standby-archive-", dir=destination.parent) as staging:
        snapshot = Path(staging) / "task"
        shutil.copytree(task, snapshot)
        shutil.copy2(repo / "active/evm/foundry.toml", snapshot / "foundry.toml")
        for selected in networks:
            network_snapshot = snapshot / "config" / selected / "network.env"
            if network_snapshot.exists():
                raise ValueError("network.env is reserved for the archive snapshot")
            shutil.copy2(repo / "config" / f"{selected}.env", network_snapshot)
        if files(task) != all_files:
            raise ValueError("invocation changed during archive; no source files removed")
        # mkdir refuses even an empty existing destination, unlike rename on POSIX.
        destination.mkdir()
        try:
            shutil.copytree(snapshot, destination, dirs_exist_ok=True)
            archived = files(destination)
            if any(archived.get(name) != data for name, data in all_files.items()):
                raise ValueError("archive artifact verification failed")
        except Exception:
            shutil.rmtree(destination)
            raise
    if files(task) != all_files:
        raise ValueError("invocation changed during archive; archive retained and no source files removed")
    for name in INVOCATION_DIRS:
        source = task / name
        if source.exists():
            shutil.rmtree(source)
    for name in INVOCATION_FILES:
        source = task / name
        if source.exists():
            source.unlink()
    if files(task) != canonical:
        raise ValueError("canonical verification failed after archive")
    print(f"Archived all finalized networks to {destination.relative_to(repo)}; standby canonical files unchanged")


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    for command in (
        "check-delay",
        "check-verifier",
        "check-release-directory-register",
        "check-release-directory-disable",
        "archive",
    ):
        target = sub.add_parser(command)
        target.add_argument("--repo", type=Path, required=True)
        target.add_argument("--task", type=Path, required=True)
        target.add_argument("--network", required=True)
        if command in ("check-release-directory-register", "check-release-directory-disable"):
            target.add_argument("--contracts-commit")
        if command == "archive":
            target.add_argument("--date", required=True)
    sub.add_parser("skip-origin").add_argument("validation", type=Path)
    sub.add_parser("check-release-directory-deps").add_argument("--project", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "skip-origin":
            content = json.loads(args.validation.read_text())
            content["skipTaskOriginValidation"] = True
            args.validation.write_text(json.dumps(content, indent=2) + "\n")
        elif args.command == "check-delay":
            check_delay(args.repo.resolve(), args.task.resolve(), args.network)
        elif args.command == "check-verifier":
            check_verifier(args.repo.resolve(), args.task.resolve(), args.network)
        elif args.command == "check-release-directory-register":
            check_release_directory_register(
                args.repo.resolve(), args.task.resolve(), args.network, args.contracts_commit
            )
        elif args.command == "check-release-directory-disable":
            check_release_directory_disable(
                args.repo.resolve(), args.task.resolve(), args.network, args.contracts_commit
            )
        elif args.command == "check-release-directory-deps":
            check_release_directory_deps(args.project.resolve())
        else:
            archive(args.repo.resolve(), args.task.resolve(), args.network, args.date)
    except (ValueError, OSError) as error:
        print(f"standby-task: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
