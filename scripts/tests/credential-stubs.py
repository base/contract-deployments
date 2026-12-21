#!/usr/bin/env python3
import os
from pathlib import Path
import subprocess
import sys


def main():
    tool, *args = sys.argv[1:]
    if tool == "ottr-cli":
        directory = Path.home() / ".ottr"
        directory.mkdir(parents=True, exist_ok=True)
        subprocess.run([
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
            "-subj", "/CN=fixture", "-addext", "subjectAltName=URI:user:///fixture@example.invalid",
            "-keyout", str(directory / "device-certificate-key.pem"), "-out", str(directory / "device-certificate.pem"),
        ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return
    if args[:2] != ["exec", "--"]:
        raise ValueError(f"unexpected mise command: {args}")
    args = args[2:]
    if args[:2] == ["cast", "call"]:
        if "incidentResponder()(address)" in args:
            print("0x000000000000000000000000000000000000beef")
        elif "getOwners()(address[])" in args:
            print("[0x0000000000000000000000000000000000009999]")
        else:
            raise ValueError(f"unexpected RPC bootstrap call: {args}")
    elif args[:2] == ["forge", "script"]:
        script = next(
            token for token in args if token.endswith((
                ":DelayUpgradeActivation",
                ":UpdateVerifierHashes",
                ":ReleaseDirectoryRegister",
                ":ReleaseDirectoryDisable",
            ))
        )
        verifier = script.endswith(":UpdateVerifierHashes")
        release_dir_register = script.endswith(":ReleaseDirectoryRegister")
        release_dir_disable = script.endswith(":ReleaseDirectoryDisable")
        release_dir = release_dir_register or release_dir_disable
        inner = args[args.index("--sig") + 2]
        if args[args.index("--sig") + 1] != "sign(address[])" or (not verifier and inner != "[]"):
            raise ValueError("fixture expects a direct delay, release-directory, or nested verifier signing simulation")
        if os.environ.get("RECORD_STATE_DIFF") != "true":
            raise ValueError("the real signer generator must inject RECORD_STATE_DIFF=true")
        env = dict(os.environ, PATH=os.environ["ORIGINAL_PATH"], HOME=os.environ["ORIGINAL_HOME"])
        if verifier:
            keys = ("DISPUTE_GAME_FACTORY_PROXY", "CURRENT_AGGREGATE_VERIFIER", "NEW_AGGREGATE_VERIFIER")
        elif release_dir_register:
            keys = (
                "INCIDENT_MULTISIG",
                "OPTIMISM_PORTAL",
                "L2_CHAIN_ID",
                "RELEASE_DIRECTORY",
                "RELEASE_TARGET",
                "RELEASE_RUNTIME_CODE_HASH",
                "ACTIVATION_TIME",
            )
        elif release_dir_disable:
            keys = (
                "INCIDENT_MULTISIG",
                "OPTIMISM_PORTAL",
                "L2_CHAIN_ID",
                "RELEASE_DIRECTORY",
                "RELEASE_TARGET",
            )
        else:
            keys = ("PROTOCOL_VERSIONS_PROXY", "UPGRADE_ID", "EXPECTED_CURRENT_TIMESTAMP", "NEW_TIMESTAMP")
        for key in keys:
            env["FIXTURE_" + key] = os.environ[key]
        env["FIXTURE_SENDER"] = args[args.index("--sender") + 1]
        env["STANDBY_STATE_DIFF_OUT"] = str(Path.cwd() / "stateDiff.json")
        source = Path(script.rsplit(":", 1)[0]).resolve()
        env["STANDBY_SCRIPT_SOURCE"] = str(source.parent if verifier else source)
        if verifier:
            env["STANDBY_OPERATION"] = "update-verifier-hashes"
            env["FIXTURE_INNER_SAFE"] = inner.strip("[]")
        elif release_dir:
            env["STANDBY_OPERATION"] = "release-directory"
            env["FIXTURE_RELEASE_DIRECTORY_OP"] = "register" if release_dir_register else "disable"
        subprocess.run(["sh", os.environ["SOURCE_ROOT"] + "/scripts/tests/run-standby-solidity.sh"], env=env, check=True)
    elif args[:2] == ["npx", "tsx"]:
        out = Path(args[args.index("--out") + 1])
        out.parent.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ, STANDBY_VALIDATION_OUT=str(out.parent / ".call-fixture.json"))
        if "UpdateVerifierHashes" in args[args.index("--forge-cmd") + 1]:
            env["STANDBY_ADDRESSES_OUT"] = str(out.parent.parent / "addresses.json")
        signer = Path(os.environ["STANDBY_SIGNER_HOME"])
        subprocess.run([os.environ["PINNED_NODE"], str(signer / "node_modules/tsx/dist/cli.mjs"), *args[2:]], cwd=signer, env=env, check=True)
    elif args[:3] == ["npm", "run", "build"]:
        marker = Path(os.environ["SIGNER_SMOKE_MARKER"])
        if Path.cwd() != (marker.parent / "signer-tool").resolve():
            raise ValueError("signer build must run from the isolated signer checkout")
        if os.environ.get("SIGNER_FAIL_NPM_BUILD") == "1":
            sys.exit(1)
        marker.write_text("built")
    elif args[:3] == ["npm", "run", "start"]:
        marker = Path(os.environ["SIGNER_SMOKE_MARKER"])
        if Path.cwd() != (marker.parent / "signer-tool").resolve():
            raise ValueError("signer entry must run from the isolated signer checkout")
        if not marker.exists() or marker.read_text() != "built":
            marker.write_text("started-without-build")
            raise ValueError("signer start must follow npm run build")
        marker.write_text("opened")
    elif args == ["npm", "ci", "--ignore-scripts"]:
        if os.environ.get("SIGNER_FAIL_NPM_CI") == "1":
            sys.exit(1)
    else:
        raise ValueError(f"unexpected fixture command: {args}")


if __name__ == "__main__":
    main()
