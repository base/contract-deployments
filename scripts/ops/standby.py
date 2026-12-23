"""Standby EVM operation config validators."""

import argparse
import json
import os
from pathlib import Path
import re
import sys

from scripts.ops.common import identifier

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


def main(argv=None):
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    for command in (
        "check-delay",
        "check-verifier",
        "check-release-directory-register",
        "check-release-directory-disable",
    ):
        target = sub.add_parser(command)
        target.add_argument("--repo", type=Path, required=True)
        target.add_argument("--task", type=Path, required=True)
        target.add_argument("--network", required=True)
        if command in ("check-release-directory-register", "check-release-directory-disable"):
            target.add_argument("--contracts-commit")
    sub.add_parser("skip-origin").add_argument("validation", type=Path)
    args = parser.parse_args(argv)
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
        else:
            check_release_directory_disable(
                args.repo.resolve(), args.task.resolve(), args.network, args.contracts_commit
            )
    except (ValueError, OSError) as error:
        print(f"standby-task: {error}", file=sys.stderr)
        return 1
    return 0
