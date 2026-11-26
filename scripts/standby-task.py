#!/usr/bin/env python3
import argparse
import ast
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
RELEASE_DIRECTORY_FORGE_STD_COMMIT = "0844d7e1fc5e60d77b68e469bff60265f236c398"
RELEASE_DIRECTORY_FORGE_STD_DIGESTS = {
    "src/Base.sol": "76b05dda37981797d3d403f29fc6cad79b46e2fc11da47d649ff13acb69158b2",
    "src/Script.sol": "cfb5be01f4ddbc037a3502dac3d487d629a4c8b58aa9e2ec48c9fa1b334d96ec",
    "src/StdChains.sol": "addc8680699ac8815f54f91e731be3b0a1768da5daba822c27e3492807e0a92c",
    "src/StdCheats.sol": "8ffbcd456929e69a8b9911f39b9a8dca436da1af74527901526d13e57121dc83",
    "src/StdConstants.sol": "17dfd996881264de1e6af6697a3dc7a56ae8ff0717e4cb4f1685bd7fb3a45147",
    "src/StdJson.sol": "95c69f1c24a366a2d90e7c301ed61d165ccc42f9ccd6c468e5ede2950712c9fb",
    "src/StdMath.sol": "fcbc863654bf85df25a3af051491c7bb40fcda83dea1bca58a69e5fe3dd772fa",
    "src/StdStorage.sol": "c09178fd432f7582d7e9154bf5bafc56404e1aa53c29563e6494cd076f90e15f",
    "src/StdStyle.sol": "3803f5f2ef9a9a7f07342ee3a0522a615834d13130aeeeb9c1ef0444520fbc17",
    "src/StdUtils.sol": "5e40cd3d1bac6bb3268a28e9375a4c385a3b92aca109191173af0be9ec6c4de9",
    "src/Vm.sol": "027e1c5a01c29d296719b07186c93c1636d35c23aa8c8cc3b3d2d0c8ea9f08c9",
    "src/console.sol": "576b1781bbbf2ab8ca366622689ca989d075286936ca0d7341ce1dee3bb9f389",
    "src/console2.sol": "62d8ccbd118fec4f99c5e847322d6ca0d7fbe6a0a16e5a26b0590869fcd69357",
    "src/interfaces/IMulticall3.sol": "890a5b361034daa6006b3ba2275e743cd6197c4d81e3df5732cdce731d3c0868",
    "src/safeconsole.sol": "fd74d8ed377e1470217cd6dce7699dcbc4e79b3893f17ae2a298c0e7e4418181",
}
RELEASE_DIRECTORY_SOLADY_COMMIT = "502cc1ea718e6fa73b380635ee0868b0740595f0"
RELEASE_DIRECTORY_SOLADY_DIGESTS = {
    "src/utils/LibSort.sol": "6d288cb72fcc343819bcc9d0e804dac92d7a3c9e641bcac6bf567df746a3bb09",
}
RELEASE_DIRECTORY_DEP_SPECS = (
    ("contracts", "base/contracts", RELEASE_DIRECTORY_CONTRACTS_COMMIT, RELEASE_DIRECTORY_CONTRACT_DIGESTS),
    ("forge-std", "foundry-rs/forge-std", RELEASE_DIRECTORY_FORGE_STD_COMMIT, RELEASE_DIRECTORY_FORGE_STD_DIGESTS),
    ("solady", "Vectorized/solady", RELEASE_DIRECTORY_SOLADY_COMMIT, RELEASE_DIRECTORY_SOLADY_DIGESTS),
)
RELEASE_DIRECTORY_SOLC_VERSION = "0.8.15"
RELEASE_DIRECTORY_EXPECTED_EFFECTIVE_CONFIG = {
    "solc": None,
    "auto_detect_solc": True,
    "ffi": False,
    "offline": False,
    "src": "src",
    "script": "script",
    "out": "out",
    "libs": ["lib"],
    "include_paths": [],
    "allow_paths": [],
    "auto_detect_remappings": True,
    "optimizer": True,
    "optimizer_runs": 200,
    "via_ir": False,
    "bytecode_hash": "ipfs",
    "evm_version": "prague",
}
RELEASE_DIRECTORY_CANONICAL_REMAPPINGS = {
    "@base-contracts/": "lib/contracts/",
    "interfaces/": "lib/contracts/interfaces/",
    "src/": "lib/contracts/src/",
    "forge-std/": "lib/forge-std/src/",
}
RELEASE_DIRECTORY_OPTIONAL_CANONICAL_REMAPPINGS = {
    "contracts/": "lib/contracts/src/",
    "solady/": "lib/solady/src/",
}
RELEASE_DIRECTORY_WATCHED_PREFIXES = (
    "@base-contracts/",
    "interfaces/",
    "src/",
    "forge-std/",
    "contracts/",
    "solady/",
    "lib/",
    "scripts/",
    "standby/",
)
RELEASE_DIRECTORY_SAFE_FOUNDRY_ENV = {
    "FOUNDRY_BROADCAST",
    "FOUNDRY_ETH_RPC_URL",
    "FOUNDRY_CHAIN",
    "FOUNDRY_VERBOSITY",
    "FOUNDRY_DISABLE_NIGHTLY_WARNING",
}
RELEASE_DIRECTORY_ALLOWED_VALUE_FLAGS = {
    "--rpc-url",
    "--sig",
    "--sender",
    "--hd-paths",
    "--fork-block-number",
}
RELEASE_DIRECTORY_ALLOWED_BOOL_FLAGS = {
    "--ledger",
    "--broadcast",
    "--json",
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



def _validate_release_directory_remappings(entries, source_label):
    seen = {}
    all_canonical = {
        **RELEASE_DIRECTORY_CANONICAL_REMAPPINGS,
        **RELEASE_DIRECTORY_OPTIONAL_CANONICAL_REMAPPINGS,
    }
    for raw in entries:
        entry = raw.strip()
        if not entry:
            continue
        if "=" not in entry:
            raise ValueError(f"invalid remapping in {source_label}: {entry}")
        lhs, target = entry.split("=", 1)
        if ":" in lhs:
            context, prefix = lhs.split(":", 1)
        else:
            context, prefix = "", lhs
        if not prefix:
            raise ValueError(f"empty remapping prefix not allowed in {source_label}: {entry}")
        overlaps = any(prefix.startswith(w) or w.startswith(prefix) for w in RELEASE_DIRECTORY_WATCHED_PREFIXES)
        if not overlaps:
            continue
        if context:
            raise ValueError(f"context-scoped remapping not allowed in {source_label}: {entry}")
        expected = all_canonical.get(prefix)
        if expected is None or target != expected:
            raise ValueError(f"non-canonical remapping in {source_label}: {entry}")
        seen[prefix] = target
    for prefix, expected in RELEASE_DIRECTORY_CANONICAL_REMAPPINGS.items():
        if seen.get(prefix) != expected:
            raise ValueError(f"missing canonical remapping {prefix}={expected} in {source_label}")


def _check_release_directory_foundry_env_and_config(project):
    for key in sorted(os.environ):
        if (
            key.startswith("DAPP_")
            or key.startswith("SVM_")
            or key in ("SOLC", "SOLC_VERSION")
            or (key.startswith("FOUNDRY_") and key not in RELEASE_DIRECTORY_SAFE_FOUNDRY_ENV)
        ):
            raise ValueError(f"unsupported Foundry environment override for release-directory operation: {key}")
    current = project.resolve()
    for directory in (current, *current.parents):
        remappings_file = directory / "remappings.txt"
        if os.path.lexists(remappings_file):
            raise ValueError(f"unexpected remappings.txt not allowed for release-directory operation: {remappings_file}")
        if (directory / ".git").exists():
            break
    config_path = project / "foundry.toml"
    if config_path.is_symlink() or not config_path.is_file():
        raise ValueError(f"missing canonical foundry.toml at {config_path}")
    profile = _parse_foundry_default_profile(config_path)
    for compiler_key in ("solc", "solc_version"):
        if compiler_key in profile:
            raise ValueError(f"non-canonical {compiler_key} override in {config_path}: {profile[compiler_key]!r}")
    if profile.get("auto_detect_solc") is not True:
        raise ValueError(f"non-canonical auto_detect_solc in {config_path}: {profile.get('auto_detect_solc')!r}")
    if profile.get("ffi", False) is not False:
        raise ValueError(f"non-canonical ffi in {config_path}: {profile.get('ffi')!r}")
    if profile.get("offline", False) is not False:
        raise ValueError(f"non-canonical offline in {config_path}: {profile.get('offline')!r}")
    if profile.get("src", "src") != "src":
        raise ValueError(f"non-canonical src in {config_path}: {profile.get('src')!r}")
    if profile.get("script", "script") != "script":
        raise ValueError(f"non-canonical script in {config_path}: {profile.get('script')!r}")
    if profile.get("out", "out") != "out":
        raise ValueError(f"non-canonical out in {config_path}: {profile.get('out')!r}")
    if profile.get("optimizer", True) is not True:
        raise ValueError(f"non-canonical optimizer in {config_path}: {profile.get('optimizer')!r}")
    if profile.get("optimizer_runs", 200) != 200:
        raise ValueError(f"non-canonical optimizer_runs in {config_path}: {profile.get('optimizer_runs')!r}")
    via_ir = profile.get("via_ir", profile.get("via-ir", False))
    if via_ir is not False:
        raise ValueError(f"non-canonical via_ir in {config_path}: {via_ir!r}")
    if profile.get("bytecode_hash", "ipfs") != "ipfs":
        raise ValueError(f"non-canonical bytecode_hash in {config_path}: {profile.get('bytecode_hash')!r}")
    if profile.get("evm_version", "prague") != "prague":
        raise ValueError(f"non-canonical evm_version in {config_path}: {profile.get('evm_version')!r}")
    if profile.get("auto_detect_remappings", True) is not True:
        raise ValueError(f"non-canonical auto_detect_remappings in {config_path}: {profile.get('auto_detect_remappings')!r}")
    libs = profile.get("libs", ["lib"])
    if libs != ["lib"]:
        raise ValueError(f"non-canonical libs in {config_path}: {libs}")
    for key in ("include_paths", "allow_paths"):
        if profile.get(key, []):
            raise ValueError(f"non-canonical {key} in {config_path}: {profile[key]}")
    remappings = profile.get("remappings")
    if not isinstance(remappings, list) or not all(isinstance(item, str) for item in remappings):
        raise ValueError(f"missing remappings list in {config_path}")
    _validate_release_directory_remappings(remappings, str(config_path))


def _strip_toml_comment(line):
    active_delim = None
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if active_delim == '"' and ch == "\\":
            escaped = True
            continue
        if active_delim:
            if ch == active_delim:
                active_delim = None
            continue
        if ch in ("'", '"'):
            active_delim = ch
        elif ch == "#":
            return line[:idx]
    return line


def _parse_foundry_default_profile_fallback(text, config_path):
    section = None
    body_lines = []
    for raw in text.splitlines():
        stripped = _strip_toml_comment(raw).strip()
        if not stripped:
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1].strip()
            continue
        if section is None and re.match(r"""^["']?profile\b""", stripped):
            raise ValueError(f"unsupported dotted profile key in {config_path}: {stripped}")
        if section == "profile.default":
            body_lines.append(stripped)
    if not body_lines:
        raise ValueError(f"invalid [profile.default] in {config_path}")
    profile = {}
    idx = 0
    while idx < len(body_lines):
        line = body_lines[idx]
        if "=" not in line:
            raise ValueError(f"invalid line in [profile.default] of {config_path}: {line}")
        key, raw_val = [part.strip() for part in line.split("=", 1)]
        if not re.fullmatch(r"[A-Za-z0-9_-]+", key):
            raise ValueError(f"unsupported key syntax in [profile.default] of {config_path}: {key}")
        if key in profile:
            raise ValueError(f"duplicate key in [profile.default] of {config_path}: {key}")
        buf = raw_val
        bracket_depth = buf.count("[") - buf.count("]")
        brace_depth = buf.count("{") - buf.count("}")
        while (bracket_depth > 0 or brace_depth > 0) and idx + 1 < len(body_lines):
            idx += 1
            buf += "\n" + body_lines[idx]
            bracket_depth += body_lines[idx].count("[") - body_lines[idx].count("]")
            brace_depth += body_lines[idx].count("{") - body_lines[idx].count("}")
        if bracket_depth != 0 or brace_depth != 0:
            raise ValueError(f"unterminated value for {key} in {config_path}")
        if buf == "true":
            value = True
        elif buf == "false":
            value = False
        elif buf.startswith("[") and "{" not in buf:
            try:
                value = ast.literal_eval(buf)
            except (SyntaxError, ValueError):
                raise ValueError(f"invalid {key} in {config_path}") from None
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                raise ValueError(f"invalid {key} in {config_path}")
        elif buf.startswith("[") or buf.startswith("{"):
            value = buf
        else:
            try:
                value = ast.literal_eval(buf)
            except (SyntaxError, ValueError):
                raise ValueError(f"invalid {key} in {config_path}") from None
        profile[key] = value
        idx += 1
    return profile


def _parse_foundry_default_profile(config_path):
    text = config_path.read_text(encoding="utf-8")
    try:
        import tomllib
    except ModuleNotFoundError:
        return _parse_foundry_default_profile_fallback(text, config_path)
    try:
        config = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ValueError(f"invalid foundry.toml at {config_path}: {error}") from None
    profiles = config.get("profile")
    if not isinstance(profiles, dict):
        raise ValueError(f"invalid [profile.default] in {config_path}")
    profile = profiles.get("default")
    if not isinstance(profile, dict):
        raise ValueError(f"invalid [profile.default] in {config_path}")
    return profile


def _verify_pinned_dependency(project_root, lib_dir, dir_name, label, expected_commit, digests):
    dep_dir = lib_dir / dir_name
    expected_dep_root = project_root / "lib" / dir_name
    if dep_dir.is_symlink() or not dep_dir.is_dir():
        raise ValueError(
            f"missing or symlinked {label} checkout at {dep_dir}; run make TASK_NETWORK=<network> deps"
        )
    if Path(os.path.realpath(dep_dir)) != expected_dep_root:
        raise ValueError(
            f"{label} checkout at {dep_dir} resolves outside pinned lib root {expected_dep_root}; "
            "run make TASK_NETWORK=<network> deps"
        )
    git_meta = dep_dir / ".git"
    if os.path.lexists(git_meta):
        if git_meta.is_symlink():
            raise ValueError(f"symlinked .git metadata not allowed in {dep_dir}")
        try:
            head = git(dep_dir, "rev-parse", "HEAD").decode().strip()
            dirty = git(dep_dir, "status", "--porcelain").decode().strip()
        except subprocess.CalledProcessError:
            raise ValueError(f"cannot verify {label} git checkout at {dep_dir}") from None
        if head != expected_commit:
            raise ValueError(
                f"stale {label} checkout at {dep_dir}: found {head}, "
                f"expected reviewed pin {expected_commit}; run make TASK_NETWORK=<network> deps"
            )
        if dirty:
            raise ValueError(
                f"dirty {label} checkout at {dep_dir}; run make TASK_NETWORK=<network> deps"
            )
    for rel, expected_digest in digests.items():
        cursor = dep_dir
        for part in Path(rel).parts:
            cursor = cursor / part
            if cursor.is_symlink():
                raise ValueError(
                    f"symlink not allowed in {label} dependency {rel} at {cursor}; "
                    "run make TASK_NETWORK=<network> deps"
                )
        path = dep_dir / rel
        real_path = Path(os.path.realpath(path))
        if not real_path.is_file() or not real_path.is_relative_to(expected_dep_root) or real_path != expected_dep_root / rel:
            raise ValueError(
                f"incomplete or relocated {label} checkout at {dep_dir}: missing or invalid {rel}; "
                "run make TASK_NETWORK=<network> deps"
            )
        actual_digest = hashlib.sha256(real_path.read_bytes()).hexdigest()
        if actual_digest != expected_digest:
            raise ValueError(
                f"{label} file {rel} does not match reviewed pin {expected_commit}; "
                "run make TASK_NETWORK=<network> deps"
            )


def check_release_directory_deps(project):
    project_root = Path(os.path.realpath(project))
    lib_dir = project / "lib"
    if lib_dir.is_symlink() or not lib_dir.is_dir() or Path(os.path.realpath(lib_dir)) != project_root / "lib":
        raise ValueError(
            f"missing or symlinked lib directory at {lib_dir}; run make TASK_NETWORK=<network> deps"
        )
    for dir_name, label, expected_commit, digests in RELEASE_DIRECTORY_DEP_SPECS:
        _verify_pinned_dependency(project_root, lib_dir, dir_name, label, expected_commit, digests)
    _check_release_directory_foundry_env_and_config(project)


def run_release_directory_forge(command, project):
    tokens = list(command)
    if tokens and tokens[0] == "--":
        tokens = tokens[1:]
    if not tokens:
        raise ValueError("missing forge command")
    check_release_directory_deps(project)
    forge_idx = next((idx for idx, token in enumerate(tokens) if Path(token).name == "forge"), None)
    if forge_idx is None or forge_idx + 1 >= len(tokens):
        raise ValueError("release-directory forge wrapper requires a forge build or forge script command")
    prefix = tokens[:forge_idx]
    if prefix and not (len(prefix) == 3 and Path(prefix[0]).name == "mise" and prefix[1] == "exec" and prefix[2] == "--"):
        raise ValueError(f"unsupported launcher prefix for release-directory forge: {' '.join(prefix)}")
    subcommand = tokens[forge_idx + 1]
    if subcommand not in ("build", "script"):
        raise ValueError(f"unsupported forge subcommand for release-directory operation: {subcommand}")
    idx = forge_idx + 2
    while idx < len(tokens):
        token = tokens[idx]
        if token.startswith("-"):
            if token in RELEASE_DIRECTORY_ALLOWED_BOOL_FLAGS or re.fullmatch(r"-v{1,5}", token):
                idx += 1
            elif token in RELEASE_DIRECTORY_ALLOWED_VALUE_FLAGS:
                if idx + 1 >= len(tokens):
                    raise ValueError(f"missing value for forge flag: {token}")
                idx += 2
            elif "=" in token and token.split("=", 1)[0] in RELEASE_DIRECTORY_ALLOWED_VALUE_FLAGS:
                idx += 1
            else:
                raise ValueError(f"unsupported forge flag for release-directory operation: {token}")
        else:
            idx += 1
    cfg_cmd = [*tokens[:forge_idx + 1], "config", "--json"]
    cfg_proc = subprocess.run(cfg_cmd, cwd=project, capture_output=True, text=True)
    if cfg_proc.returncode != 0:
        detail = (cfg_proc.stderr or cfg_proc.stdout).strip()
        raise ValueError(f"failed to inspect forge config: {detail}")
    try:
        effective_cfg = json.loads(cfg_proc.stdout)
    except json.JSONDecodeError as error:
        raise ValueError(f"invalid forge config output: {error}") from None
    for key, expected in RELEASE_DIRECTORY_EXPECTED_EFFECTIVE_CONFIG.items():
        actual = effective_cfg.get(key)
        if actual != expected:
            raise ValueError(
                f"non-canonical effective forge {key}: {actual!r} (expected {expected!r})"
            )
    remappings_cmd = [*tokens[:forge_idx + 1], "remappings"]
    proc = subprocess.run(remappings_cmd, cwd=project, capture_output=True, text=True)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise ValueError(f"failed to inspect forge remappings: {detail}")
    _validate_release_directory_remappings(proc.stdout.splitlines(), "forge remappings")
    forge_env = dict(os.environ)
    forge_env["FOUNDRY_SOLC_VERSION"] = RELEASE_DIRECTORY_SOLC_VERSION
    return subprocess.call(tokens, cwd=project, env=forge_env)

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
    forge_runner = sub.add_parser("run-release-directory-forge")
    forge_runner.add_argument("--project", type=Path)
    forge_runner.add_argument("forge_cmd", nargs=argparse.REMAINDER)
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
        elif args.command == "run-release-directory-forge":
            project = args.project.resolve() if args.project else Path.cwd().resolve()
            return run_release_directory_forge(args.forge_cmd, project)
        else:
            archive(args.repo.resolve(), args.task.resolve(), args.network, args.date)
    except (ValueError, OSError) as error:
        print(f"standby-task: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
