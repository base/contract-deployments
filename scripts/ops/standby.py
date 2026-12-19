"""Standby EVM operation config validators and operation registry."""

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import sys

from scripts.ops.archive import archive_standby as archive
from scripts.ops.common import identifier, parse_env_inputs

RELEASE_DIRECTORY_CONTRACTS_COMMIT = "385f21a41f277d287db92fffe88dca41299162ea"
VERIFIER_CONTRACTS_COMMIT = "8c21f6d08a36b4059ae2bb8938f1e7e758a0e962"


def _check_hex_value(values, key, hex_len, allow_zero=False):
    value = values.get(key, "")
    if not re.fullmatch(rf"0x[0-9a-fA-F]{{{hex_len}}}", value):
        raise ValueError(f"invalid {key}: expected a {hex_len // 2}-byte hex value")
    if not allow_zero and int(value, 16) == 0:
        raise ValueError(f"invalid {key}: expected a nonzero {hex_len // 2}-byte hex value")
    return value


def _check_standby_common(repo, task, network):
    identifier(task.name, "task identifier")
    identifier(network, "network identifier")
    config = task / "config" / network
    if os.path.lexists(config / "network.env"):
        raise ValueError("network.env is reserved for the archive snapshot")
    values = parse_env_inputs(config / ".env")
    if "RECORD_STATE_DIFF" in values:
        raise ValueError("RECORD_STATE_DIFF is injected by the signer tool, not a task input")
    return config, values


def _check_standby_files(repo, config, network):
    if not (config / "README.md").is_file():
        raise ValueError("missing signer README")
    if not (repo / "config" / f"{network}.env").is_file():
        raise ValueError("missing global network configuration")


def check_delay(repo, task, network):
    config, values = _check_standby_common(repo, task, network)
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
    _check_standby_files(repo, config, network)
    print(f"Prepared {task.name}/config/{network}; canonical files are unchanged")


def check_verifier(repo, task, network):
    config, values = _check_standby_common(repo, task, network)
    if values.get("BASE_CONTRACTS_COMMIT") != VERIFIER_CONTRACTS_COMMIT:
        raise ValueError("unsupported BASE_CONTRACTS_COMMIT; requires AggregateVerifier 0.3.0 at the reviewed pin")
    game_type = values.get("GAME_TYPE", "")
    if not re.fullmatch(r"0|[1-9][0-9]*", game_type) or int(game_type) >= 1 << 32:
        raise ValueError("invalid GAME_TYPE")
    fields = {
        "CURRENT_AGGREGATE_VERIFIER": 40,
        **{
            f"AGGREGATE_VERIFIER_{name}_HASH": 64
            for name in ("TEE_IMAGE", "ZK_RANGE", "ZK_AGGREGATE")
        },
    }
    for key, length in fields.items():
        value = values.get(key, "")
        if not re.fullmatch(rf"0x[0-9a-fA-F]{{{length}}}", value) or int(value, 16) == 0:
            raise ValueError(f"invalid {key}: expected a nonzero {length // 2}-byte hex value")
    unknown = values.keys() - fields.keys() - {"BASE_CONTRACTS_COMMIT", "GAME_TYPE"}
    if unknown:
        raise ValueError(f"unexpected task inputs: {', '.join(sorted(unknown))}")
    _check_standby_files(repo, config, network)
    print(f"Prepared {task.name}/config/{network}; canonical files are unchanged")


def _check_release_directory_common(repo, task, network, required_keys, contracts_commit=None):
    config, values = _check_standby_common(repo, task, network)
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
    _check_standby_files(repo, config, network)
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


def skip_origin(validation_path):
    content = json.loads(validation_path.read_text(encoding="utf-8"))
    content["skipTaskOriginValidation"] = True
    validation_path.write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8")


@dataclass(frozen=True)
class StandbyCheckSpec:
    fn: object
    accepts_contracts_commit: bool = False


STANDBY_CHECKS = {
    "check-delay": StandbyCheckSpec(check_delay),
    "check-verifier": StandbyCheckSpec(check_verifier),
    "check-release-directory-register": StandbyCheckSpec(
        check_release_directory_register, accepts_contracts_commit=True
    ),
    "check-release-directory-disable": StandbyCheckSpec(
        check_release_directory_disable, accepts_contracts_commit=True
    ),
}


def main(argv=None):
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    for command, spec in STANDBY_CHECKS.items():
        target = sub.add_parser(command)
        target.add_argument("--repo", type=Path, required=True)
        target.add_argument("--task", type=Path, required=True)
        target.add_argument("--network", required=True)
        if spec.accepts_contracts_commit:
            target.add_argument("--contracts-commit")
    archiver = sub.add_parser("archive")
    archiver.add_argument("--repo", type=Path, required=True)
    archiver.add_argument("--task", type=Path, required=True)
    archiver.add_argument("--network", required=True)
    archiver.add_argument("--date", required=True)
    sub.add_parser("skip-origin").add_argument("validation", type=Path)

    args = parser.parse_args(argv)
    try:
        if args.command == "skip-origin":
            skip_origin(args.validation)
        elif args.command == "archive":
            archive(args.repo.resolve(), args.task.resolve(), args.network, args.date)
        else:
            spec = STANDBY_CHECKS[args.command]
            if spec.accepts_contracts_commit:
                spec.fn(args.repo.resolve(), args.task.resolve(), args.network, args.contracts_commit)
            else:
                spec.fn(args.repo.resolve(), args.task.resolve(), args.network)
    except (ValueError, OSError) as error:
        print(f"standby-task: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
