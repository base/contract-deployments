import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
OPERATION = "delay-upgrade-activation"
INVOCATION_DIRS = {"config", "records", "signatures", "status.json"}


def run(*args, cwd, env=None):
    return subprocess.run(args, cwd=cwd, env=env, text=True, capture_output=True)


def copy_canonical_task(source, target):
    shutil.copytree(source, target, ignore=lambda directory, names: INVOCATION_DIRS if Path(directory) == source else set())


class StandbyFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        for name in ("Makefile", "Multisig.mk", "scripts/Standby.mk", "scripts/standby-task.py", "scripts/validation-drift.py",
                     "scripts/task-status.py", "scripts/task-status.schema.json", "active/evm/foundry.toml"):
            target = self.repo / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, target)
        self.task = self.repo / "standby/evm/tasks" / OPERATION
        copy_canonical_task(ROOT / "standby/evm/tasks" / OPERATION, self.task)
        self.env = dict(os.environ)
        for args in (("init", "-qb", "main"), ("add", "."),
                     ("-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture"),
                     ("update-ref", "refs/remotes/origin/main", "HEAD")):
            result = run("git", *args, cwd=self.repo)
            self.assertEqual(result.returncode, 0, result.stderr)
        self.config = self.task / "config/local"
        self.config.mkdir(parents=True)
        (self.repo / "config").mkdir()
        (self.repo / "config/local.env").write_text("L1_RPC_URL=http://127.0.0.1:1\nLEDGER_ACCOUNT=0\nPROTOCOL_VERSIONS_PROXY=0x0000000000000000000000000000000000001234\n")
        (self.config / ".env").write_text("BASE_CONTRACTS_COMMIT=385f21a41f277d287db92fffe88dca41299162ea\nUPGRADE_ID=0\nEXPECTED_CURRENT_TIMESTAMP=10000\nNEW_TIMESTAMP=20000\n")
        (self.config / "README.md").write_text("# Fixture delay\n\nStatus: READY TO SIGN\n")

    def make(self, target=None, network="local", *inputs):
        args = ["make"]
        if network is not None:
            args.append(f"TASK_NETWORK={network}")
        if target:
            args.append(target)
        return run(*args, *inputs, cwd=self.task, env=self.env)

    def snapshot(self):
        return {str(p.relative_to(self.task)): p.read_bytes() for p in self.task.rglob("*") if p.is_file()}

    def finalize(self, network="local", status="EXECUTED"):
        config = self.task / "config" / network
        config.mkdir(parents=True, exist_ok=True)
        (config / "README.md").write_text(f"# Fixture\n\nStatus: {status}\n")
        (config / "validations").mkdir(exist_ok=True)
        (config / "validations/base-signer.json").write_text('{"cmd":"exit 91","final":true}\n')
        (config / "addresses.json").write_text('{"fixture":"address"}\n')
        if network != "local":
            shutil.copy2(self.repo / "config/local.env", self.repo / "config" / f"{network}.env")
        signatures = self.task / "signatures" / network
        signatures.mkdir(parents=True, exist_ok=True)
        (signatures / "bundle.json").write_text("signature artifact\n")
        records = self.task / "records/DelayUpgradeActivation.s.sol/31337"
        records.mkdir(parents=True, exist_ok=True)
        (records / "run-final.json").write_text("final record\n")
        path = self.task / "status.json"
        data = json.loads(path.read_text()) if path.exists() else {
            "schema_version": 1, "task": self.task.name, "kind": "standby",
            "last_updated": "2026-10-20T00:00:00Z", "networks": {},
        }
        executed = "EXECUTED" in status
        data["networks"][network] = {
            "step": "executed" if executed else "canceled", "pr": None, "blocksec_ticket": None,
            "signatures": {}, "executed_tx": "0x" + "ab" * 32 if executed else None,
        }
        path.write_text(json.dumps(data) + "\n")


class StandbyLifecycle(StandbyFixture):
    def test_verifier_canonical_has_no_invocation_data(self):
        task = ROOT / "standby/evm/tasks/update-verifier-hashes"
        self.assertTrue(task.is_dir(), "canonical verifier standby operation is missing")
        self.assertTrue((task / "Makefile").is_file())
        self.assertTrue((task / "FACILITATOR.md").is_file())
        self.assertTrue(all(not (task / name).exists() for name in INVOCATION_DIRS))
        self.assertFalse(any(path.suffix == ".json" or path.name == ".env" for path in task.rglob("*")))

    def test_verifier_archive_preserves_canonical_bytes(self):
        source = ROOT / "standby/evm/tasks/update-verifier-hashes"
        self.assertTrue(source.is_dir(), "canonical verifier standby operation is missing")
        self.task = self.repo / "standby/evm/tasks/update-verifier-hashes"
        copy_canonical_task(source, self.task)
        self.config = self.task / "config/local"
        self.config.mkdir(parents=True)
        (self.config / ".env").write_text(
            "BASE_CONTRACTS_COMMIT=8c21f6d08a36b4059ae2bb8938f1e7e758a0e962\nGAME_TYPE=42\n"
            "CURRENT_AGGREGATE_VERIFIER=0x0000000000000000000000000000000000001111\n"
            + "".join(f"AGGREGATE_VERIFIER_{key}_HASH=0x{value:064x}\n" for key, value in (("TEE_IMAGE", 4), ("ZK_RANGE", 5), ("ZK_AGGREGATE", 6)))
        )
        result = run("git", "add", ".", cwd=self.repo)
        self.assertEqual(result.returncode, 0, result.stderr)
        result = run("git", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "canonical verifier", cwd=self.repo)
        self.assertEqual(result.returncode, 0, result.stderr)
        run("git", "update-ref", "refs/remotes/origin/main", "HEAD", cwd=self.repo)
        self.finalize()
        before = self.snapshot()
        result = self.make("archive-task", "local", "TASK_DATE=2026-10-14")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        archive = self.repo / "archive/evm/2026-10-14-update-verifier-hashes"
        self.assertEqual(self.snapshot(), {name: data for name, data in before.items() if name.split("/")[0] not in INVOCATION_DIRS})
        for name, data in before.items():
            self.assertEqual((archive / name).read_bytes(), data, name)

    def test_default_goal_prepares_without_archiving(self):
        self.finalize()
        before = self.snapshot()
        result = self.make(None, "local", "TASK_DATE=2026-10-13")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse((self.repo / "archive").exists())

    def test_every_command_requires_command_line_network(self):
        self.env["TASK_NETWORK"] = "local"
        for target in ("prepare", "gen-validation-cb", "sign-task", "execute", "verify", "archive-task", "bootstrap-mise"):
            with self.subTest(target=target):
                result = self.make(target, None)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("command line", result.stderr)

    def test_reserved_network_snapshot_is_rejected_without_changes(self):
        for network in ("local", "other"):
            config = self.task / "config" / network
            config.mkdir(exist_ok=True)
            reserved = config / "network.env"
            reserved.write_bytes((self.repo / "config/local.env").read_bytes())
            before = self.snapshot()
            for target in ("prepare", "build", "validate", "gen-validation-cb", "execute", "verify", "deps"):
                with self.subTest(network=network, target=target):
                    result = self.make(target, "local", *([] if target == "prepare" else ["-n"]))
                    self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIn("network.env is reserved for the archive snapshot", result.stderr)
                    self.assertEqual(self.snapshot(), before)
            result = run("python3", str(self.repo / "scripts/standby-task.py"), "check-delay", "--repo", str(self.repo), "--task", str(self.task), "--network", network, cwd=self.repo)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("network.env is reserved for the archive snapshot", result.stderr)
            self.assertEqual(self.snapshot(), before)
            reserved.unlink()

    def test_archive_is_lossless_and_canonical_unchanged(self):
        self.finalize(status="[EXECUTED](https://example.invalid/tx/fixture)")
        self.finalize("other", "CANCELED https://example.invalid/incident/fixture")
        before = self.snapshot()
        result = self.make("archive-task", "local", "TASK_DATE=2026-10-13")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        archived = self.repo / "archive/evm/2026-10-13-delay-upgrade-activation"
        for name, data in before.items():
            self.assertEqual((archived / name).read_bytes(), data, name)
        canonical = {name: data for name, data in before.items() if name.split("/")[0] not in INVOCATION_DIRS}
        self.assertEqual(self.snapshot(), canonical)
        for name in INVOCATION_DIRS:
            self.assertFalse(os.path.lexists(self.task / name))
        self.assertEqual((archived / "foundry.toml").read_bytes(), (self.repo / "active/evm/foundry.toml").read_bytes())
        for network in ("local", "other"):
            self.assertEqual((archived / "config" / network / "network.env").read_bytes(), (self.repo / "config" / f"{network}.env").read_bytes())
        self.task = archived
        before = self.snapshot()
        result = self.make("execute", "local", "-n")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("network.env is reserved for the archive snapshot", result.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_verifier_every_command_requires_command_line_network(self):
        self.task = self.repo / "standby/evm/tasks/update-verifier-hashes"
        copy_canonical_task(ROOT / "standby/evm/tasks/update-verifier-hashes", self.task)
        self.env["TASK_NETWORK"] = "local"
        for target in ("prepare", "deps", "build", "deploy", "verify", "validate", "gen-validation-cb", "gen-validation-sc", "approve-cb", "approve-sc", "execute", "post-check", "archive-task", "sign-task", "bootstrap-mise"):
            with self.subTest(target=target):
                result = self.make(target, None)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("command line", result.stderr)

    def test_verifier_origin_is_skipped_only_outside_mainnet(self):
        self.task = self.repo / "standby/evm/tasks/update-verifier-hashes"
        copy_canonical_task(ROOT / "standby/evm/tasks/update-verifier-hashes", self.task)
        for network in ("local", "mainnet"):
            config = self.task / "config" / network
            config.mkdir(parents=True)
            (config / ".env").write_text("BASE_CONTRACTS_COMMIT=8c21f6d08a36b4059ae2bb8938f1e7e758a0e962\n")
            if network != "local":
                shutil.copy2(self.repo / "config/local.env", self.repo / "config" / f"{network}.env")
            for target in ("gen-validation-cb", "gen-validation-sc"):
                result = self.make(target, network, "-n", "CB_SENDER=0x0000000000000000000000000000000000009999", "SC_SENDER=0x0000000000000000000000000000000000009999", "NEW_AGGREGATE_VERIFIER=0x0000000000000000000000000000000000002222")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual("skip-origin" in result.stdout, network != "mainnet")

    def test_archive_refuses_pending_other_network_without_data_loss(self):
        self.finalize()
        pending = self.task / "config/other"
        pending.mkdir()
        (pending / "README.md").write_text("Status: READY TO SIGN\n")
        before = self.snapshot()
        result = self.make("archive-task", "local", "TASK_DATE=2026-10-13")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not finalized", result.stdout + result.stderr)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse((self.repo / "archive").exists())

    def test_archive_rejects_invalid_or_pending_status_without_changes(self):
        self.finalize()
        path = self.task / "status.json"
        finalized = path.read_text()
        cases = [("invalid JSON", "{", "status.json"), ("missing", None, "missing status.json")]
        for field, value in (("schema_version", 2), ("kind", "active"), ("task", "wrong"),
                             ("networks", {"other": json.loads(finalized)["networks"]["local"]})):
            data = json.loads(finalized)
            data[field] = value
            cases.append((field, json.dumps(data), field))
        for step, tx, readme, message in (
            ("authoring", None, "EXECUTED", "finalized Status"),
            ("executed", None, "EXECUTED", "executed_tx"),
            ("canceled", None, "EXECUTED", "finalized Status"),
            ("authoring", None, "READY TO SIGN", "not finalized"),
        ):
            data = json.loads(finalized)
            data["networks"]["local"].update(step=step, executed_tx=tx)
            cases.append((readme, json.dumps(data), message))
        for readme, content, message in cases:
            with self.subTest(status=readme, content=content):
                (self.config / "README.md").write_text(f"Status: {readme}\n")
                if content is None:
                    path.unlink()
                else:
                    path.write_text(content)
                before = self.snapshot()
                result = self.make("archive-task", "local", "TASK_DATE=2026-10-13")
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(message, result.stderr)
                self.assertEqual(self.snapshot(), before)
                self.assertFalse((self.repo / "archive").exists())

    def test_archive_rejects_dated_operation_identifier_without_data_loss(self):
        self.finalize()
        renamed = self.task.with_name("2026-10-13-delay-upgrade-activation")
        self.task.rename(renamed)
        self.task = renamed
        before = self.snapshot()
        result = self.make("archive-task", "local", "TASK_DATE=2026-10-13")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invalid task identifier", result.stdout + result.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_archive_requires_one_authoritative_final_status(self):
        self.finalize()
        for status in ("READY TO SIGN\n\nOld incident\nStatus: EXECUTED", "", "EXECUTED\nStatus: CANCELED"):
            with self.subTest(status=status):
                (self.config / "README.md").write_text(f"# Fixture\n\nStatus: {status}\n")
                before = self.snapshot()
                result = self.make("archive-task", "local", "TASK_DATE=2026-10-13")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("not finalized", result.stdout + result.stderr)
                self.assertEqual(self.snapshot(), before)

    def test_archive_refuses_drift_overwrites_bad_dates_and_paths(self):
        self.finalize()
        guide = self.task / "FACILITATOR.md"
        original = guide.read_bytes()
        guide.write_bytes(original + b"changed\n")
        before = self.snapshot()
        result = self.make("archive-task", "local", "TASK_DATE=2026-10-13")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("differ from main", result.stdout + result.stderr)
        self.assertEqual(self.snapshot(), before)
        guide.write_bytes(original)
        before = self.snapshot()
        destination = self.repo / "archive/evm/2026-10-13-delay-upgrade-activation"
        destination.mkdir(parents=True)
        result = self.make("archive-task", "local", "TASK_DATE=2026-10-13")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("already exists", result.stdout + result.stderr)
        for value in ("2026-02-30", "../escape", "20261013"):
            with self.subTest(date=value):
                result = self.make("archive-task", "local", f"TASK_DATE={value}")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("invalid", result.stdout + result.stderr)
        result = self.make("prepare", "../escape")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invalid", result.stdout + result.stderr)
        result = run("python3", str(self.repo / "scripts/standby-task.py"), "archive", "--repo", str(self.repo / "elsewhere"), "--task", str(self.task), "--network", "local", "--date", "2026-10-14", cwd=self.repo)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must be a canonical standby task", result.stderr)
        link = self.config / "linked-signatures"
        link.symlink_to(self.task / "signatures/local/bundle.json")
        result = self.make("archive-task", "local", "TASK_DATE=2026-10-14")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("symlink not allowed", result.stderr)
        link.unlink()
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(list(destination.iterdir()), [])

    def test_operational_checkout_artifacts_are_not_inherited_or_touched(self):
        self.finalize()
        source = self.repo / "operational-checkout"
        artifacts = {name: data for name, data in self.snapshot().items() if name.split("/")[0] in INVOCATION_DIRS}
        self.task.rename(source)
        for name in artifacts:
            (source / name).chmod(0)
        copy_canonical_task(source, self.task)
        self.assertTrue(all(name.split("/")[0] not in INVOCATION_DIRS for name in self.snapshot()))
        self.config.mkdir(parents=True)
        (self.config / ".env").write_bytes(artifacts["config/local/.env"])
        (self.config / "README.md").write_text("Status: READY TO SIGN\n")
        result = self.make("prepare")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.finalize()
        result = self.make("archive-task", "local", "TASK_DATE=2026-10-13")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for name, data in artifacts.items():
            path = source / name
            self.assertEqual(path.stat().st_mode & 0o777, 0)
            path.chmod(0o600)
            self.assertEqual(path.read_bytes(), data, name)


class VerifierConfig(StandbyFixture):
    def setUp(self):
        super().setUp()
        self.values = {
            "BASE_CONTRACTS_COMMIT": "8c21f6d08a36b4059ae2bb8938f1e7e758a0e962",
            "GAME_TYPE": "42",
            "CURRENT_AGGREGATE_VERIFIER": "0x" + "12" * 20,
            "AGGREGATE_VERIFIER_TEE_IMAGE_HASH": "0x" + "34" * 32,
            "AGGREGATE_VERIFIER_ZK_RANGE_HASH": "0x" + "56" * 32,
            "AGGREGATE_VERIFIER_ZK_AGGREGATE_HASH": "0x" + "78" * 32,
        }

    def check(self):
        (self.config / ".env").write_text("".join(f"{key}={value}\n" for key, value in self.values.items()))
        return run("python3", str(self.repo / "scripts/standby-task.py"), "check-verifier", "--repo", str(self.repo), "--task", str(self.task), "--network", "local", cwd=self.repo)

    def test_supported_inputs(self):
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verifier_deps_rejects_invalid_pin_without_touching_lib(self):
        self.task = self.repo / "standby/evm/tasks/update-verifier-hashes"
        copy_canonical_task(ROOT / "standby/evm/tasks/update-verifier-hashes", self.task)
        self.config = self.task / "config/local"
        self.config.mkdir(parents=True)
        (self.config / "README.md").write_text("Status: READY TO SIGN\n")
        self.values["BASE_CONTRACTS_COMMIT"] = "38" * 20
        (self.config / ".env").write_text("".join(f"{key}={value}\n" for key, value in self.values.items()))
        overrides = self.repo / "offline.mk"
        overrides.write_text("bootstrap-mise install-eip712sign: ; @true\n")
        stub = self.repo / "offline-install.sh"
        stub.write_text("#!/bin/sh\nmkdir -p lib\nprintf 'fixture dependency\\n' > lib/installed\n")
        for jobs in ("-j1", "-j4"):
            with self.subTest(jobs=jobs):
                project = self.repo / f"project{jobs}"
                lib = project / "lib"
                lib.mkdir(parents=True)
                sentinel = lib / "existing"
                sentinel.write_bytes(b"shared dependency\n")
                before = {path: path.stat() for path in (lib, sentinel)}
                result = self.make(
                    "deps", "local", jobs, "-f", "Makefile", "-f", str(overrides),
                    f"PROJECT_DIR={project}", f"MISE_EXEC=sh {stub}", f"GOPATH={self.repo / 'gopath'}",
                )
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("unsupported BASE_CONTRACTS_COMMIT", result.stderr)
                self.assertEqual(list(lib.iterdir()), [sentinel])
                self.assertEqual(sentinel.read_bytes(), b"shared dependency\n")
                for path, original in before.items():
                    current = path.stat()
                    self.assertEqual(
                        (current.st_ino, current.st_mtime_ns, current.st_ctime_ns),
                        (original.st_ino, original.st_mtime_ns, original.st_ctime_ns),
                    )

    def test_verifier_parallel_deps_installs_after_cleaning_lib(self):
        self.task = self.repo / "standby/evm/tasks/update-verifier-hashes"
        copy_canonical_task(ROOT / "standby/evm/tasks/update-verifier-hashes", self.task)
        self.config = self.task / "config/local"
        self.config.mkdir(parents=True)
        (self.config / "README.md").write_text("Status: READY TO SIGN\n")
        (self.config / ".env").write_text("".join(f"{key}={value}\n" for key, value in self.values.items()))
        project = self.repo / "project"
        (project / "lib").mkdir(parents=True)
        (project / "lib/stale").write_bytes(b"old dependency\n")
        overrides = self.repo / "offline.mk"
        overrides.write_text(
            "bootstrap-mise install-eip712sign: ; @true\n"
            "clean-lib:\n\tsleep 1; rm -rf $(PROJECT_DIR)/lib\n"
        )
        stub = self.repo / "offline-install.sh"
        stub.write_text("#!/bin/sh\nmkdir -p lib\nprintf 'fixture dependency\\n' > lib/installed\n")
        result = self.make(
            "deps", "local", "-j4", "-f", "Makefile", "-f", str(overrides),
            f"PROJECT_DIR={project}", f"MISE_EXEC=sh {stub}", f"GOPATH={self.repo / 'gopath'}",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(sorted(path.name for path in (project / "lib").iterdir()), ["installed"])

    def test_rejects_unsupported_pin_formats_and_zero_values(self):
        for key, value in (
            ("BASE_CONTRACTS_COMMIT", "38" * 20), ("GAME_TYPE", str(2**32)),
            ("GAME_TYPE", "-1"), ("GAME_TYPE", "0x2a"),
            ("CURRENT_AGGREGATE_VERIFIER", "0x" + "00" * 20),
            ("CURRENT_AGGREGATE_VERIFIER", "0x1234"),
            ("AGGREGATE_VERIFIER_TEE_IMAGE_HASH", "0x" + "00" * 32),
            ("AGGREGATE_VERIFIER_ZK_RANGE_HASH", "0x1234"),
            ("AGGREGATE_VERIFIER_ZK_AGGREGATE_HASH", "xyz"),
        ):
            with self.subTest(key=key, value=value):
                original = self.values[key]
                self.values[key] = value
                result = self.check()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(key, result.stderr)
                self.values[key] = original

    def test_rejects_record_state_diff_and_missing_readme(self):
        self.values["RECORD_STATE_DIFF"] = "true"
        result = self.check()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("injected by the signer tool", result.stderr)
        del self.values["RECORD_STATE_DIFF"]
        (self.config / "README.md").unlink()
        result = self.check()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing signer README", result.stderr)


class VerifierArtifacts(StandbyFixture):
    def test_make_artifacts_use_only_selected_invocation_permissions(self):
        self.task = self.repo / "standby/evm/tasks/update-verifier-hashes"
        copy_canonical_task(ROOT / "standby/evm/tasks/update-verifier-hashes", self.task)
        self.config = self.task / "config/local"
        self.config.mkdir(parents=True)
        (self.config / "README.md").write_text("Status: READY TO SIGN\n")
        (self.config / ".env").write_text(
            "BASE_CONTRACTS_COMMIT=8c21f6d08a36b4059ae2bb8938f1e7e758a0e962\nGAME_TYPE=42\n"
            "CURRENT_AGGREGATE_VERIFIER=0x0000000000000000000000000000000000001111\n"
            + "".join(f"AGGREGATE_VERIFIER_{key}_HASH=0x{value:064x}\n" for key, value in (("TEE_IMAGE", 4), ("ZK_RANGE", 5), ("ZK_AGGREGATE", 6)))
        )
        project = self.repo / "active/evm"
        (project / "script").mkdir()
        shutil.copy2(ROOT / "scripts/tests/StandbyArtifacts.s.sol", project / "script/UpdateVerifierHashes.s.sol")
        forge = run("mise", "-C", str(ROOT), "which", "forge", cwd=ROOT)
        self.assertEqual(forge.returncode, 0, forge.stderr)
        self.env["PINNED_FORGE"] = forge.stdout.strip()
        wrapper = self.repo / "offline-forge.py"
        wrapper.write_text(
            "import os, subprocess, sys\n"
            "args = iter(sys.argv[1:])\n"
            "assert next(args) == 'forge'\n"
            "assert next(args) == 'script'\n"
            "command = [os.environ['PINNED_FORGE'], 'script']\n"
            "for arg in args:\n"
            "    if arg in ('--rpc-url', '--hd-paths'):\n"
            "        next(args)\n"
            "    elif arg not in ('--ledger', '--broadcast'):\n"
            "        command.append(arg)\n"
            "sys.exit(subprocess.run(command).returncode)\n"
        )
        overrides = self.repo / "offline.mk"
        overrides.write_text("bootstrap-mise: ; @true\n")
        options = (
            "-f", "Makefile", "-f", str(overrides), f"MISE_EXEC=python3 {wrapper}",
            "SCRIPT_DIR=script", "DEPLOY_SCRIPT=script/UpdateVerifierHashes.s.sol:DeployAggregateVerifier",
        )
        for target in ("deploy", "validate", "post-check"):
            with self.subTest(target=target):
                result = self.make(target, "local", *options, "WITH_ARTIFACT_PERMISSIONS=cd $(PROJECT_DIR) && $(1)")
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("not allowed to be accessed", result.stdout + result.stderr)
                result = self.make(target, "local", *options)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertFalse(list(project.glob(".verifier-foundry-*")))
        for directory in (self.task, self.task / "config/other"):
            directory.mkdir(exist_ok=True)
            with self.subTest(denied=directory):
                result = self.make("validate", "local", *options, f"PRESTATE_JSON={directory}/prestate.json")
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("not allowed to be accessed", result.stdout + result.stderr)
                self.assertFalse((directory / "prestate.json").exists())
                self.assertFalse(list(project.glob(".verifier-foundry-*")))


class ReleaseDirectoryStandby(StandbyFixture):
    REVIEWED_PIN = "385f21a41f277d287db92fffe88dca41299162ea"
    VERIFIER_PIN = "8c21f6d08a36b4059ae2bb8938f1e7e758a0e962"
    OPERATIONS = {
        "release-directory-register": (
            "check-release-directory-register",
            {
                "BASE_CONTRACTS_COMMIT": REVIEWED_PIN,
                "RELEASE_DIRECTORY": "0x" + "11" * 20,
                "RELEASE_TARGET": "0x" + "22" * 20,
                "RELEASE_RUNTIME_CODE_HASH": "0x" + "33" * 32,
                "ACTIVATION_TIME": "1800172800",
            },
        ),
        "release-directory-disable": (
            "check-release-directory-disable",
            {
                "BASE_CONTRACTS_COMMIT": REVIEWED_PIN,
                "RELEASE_DIRECTORY": "0x" + "11" * 20,
                "RELEASE_TARGET": "0x" + "22" * 20,
            },
        ),
    }

    def setUp(self):
        super().setUp()
        network_env = self.repo / "config/local.env"
        network_env.write_text(
            "L1_RPC_URL=http://127.0.0.1:1\n"
            "L2_RPC_URL=http://127.0.0.1:2\n"
            "L1_CHAIN_ID=1\n"
            "L2_CHAIN_ID=8453\n"
            "LEDGER_ACCOUNT=0\n"
            "export INCIDENT_MULTISIG=0x14536667Cd30e52C0b458BaACcB9faDA7046E056\n"
            "export OPTIMISM_PORTAL=0x49048044D57e1C92A77f79988d21Fa8fAF74E97e\n"
        )

    def _setup_op(self, op, extra_env=None):
        source = ROOT / "standby/evm/tasks" / op
        self.assertTrue(source.is_dir(), f"canonical standby operation missing: {op}")
        self.task = self.repo / "standby/evm/tasks" / op
        if self.task.exists():
            shutil.rmtree(self.task)
        copy_canonical_task(source, self.task)
        self.config = self.task / "config/local"
        self.config.mkdir(parents=True)
        _, values = self.OPERATIONS[op]
        merged = dict(values)
        if extra_env:
            merged.update(extra_env)
        (self.config / ".env").write_text("".join(f"{k}={v}\n" for k, v in merged.items()))
        (self.config / "README.md").write_text(f"# Fixture {op}\n\nStatus: READY TO SIGN\n")

    def test_ownership_templates_removed(self):
        for removed in ("release-directory-transfer-ownership", "release-directory-accept-ownership"):
            with self.subTest(removed=removed):
                self.assertFalse((ROOT / "standby/evm/tasks" / removed).exists())
        for command in ("check-release-directory-transfer-ownership", "check-release-directory-accept-ownership"):
            with self.subTest(command=command):
                result = run("python3", str(self.repo / "scripts/standby-task.py"), command, cwd=self.repo)
                self.assertNotEqual(result.returncode, 0)

    def test_canonical_directories_have_no_invocation_data(self):
        for op in self.OPERATIONS:
            with self.subTest(op=op):
                task = ROOT / "standby/evm/tasks" / op
                self.assertTrue(task.is_dir(), f"missing standby op {op}")
                self.assertTrue((task / "Makefile").is_file())
                self.assertTrue((task / "README.md").is_file())
                self.assertTrue((task / "FACILITATOR.md").is_file())
                self.assertTrue(all(not (task / name).exists() for name in INVOCATION_DIRS))
                self.assertFalse(any(p.suffix == ".json" or p.name == ".env" for p in task.rglob("*")))

    def test_every_command_requires_command_line_network(self):
        self.env["TASK_NETWORK"] = "local"
        for op in self.OPERATIONS:
            self._setup_op(op)
            for target in ("prepare", "deps", "check-deps", "build", "validate", "gen-validation-cb", "execute", "verify", "archive-task"):
                with self.subTest(op=op, target=target):
                    result = self.make(target, None)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("command line", result.stderr)

    def test_prepare_accepts_valid_inputs_and_optional_safe_nonce(self):
        for op in self.OPERATIONS:
            with self.subTest(op=op):
                self._setup_op(op)
                result = self.make("prepare", "local")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self._setup_op(op, {"SAFE_NONCE": "42"})
                result = self.make("prepare", "local")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_rejects_alternate_contracts_pin_without_touching_lib(self):
        overrides = self.repo / "offline.mk"
        overrides.write_text("bootstrap-mise install-eip712sign: ; @true\n")
        stub = self.repo / "offline-install.sh"
        stub.write_text("#!/bin/sh\nmkdir -p lib\nprintf 'overwritten\\n' > lib/installed\n")
        for op in self.OPERATIONS:
            with self.subTest(op=op):
                self._setup_op(op, {"BASE_CONTRACTS_COMMIT": self.VERIFIER_PIN})
                result = self.make("prepare", "local")
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("unsupported BASE_CONTRACTS_COMMIT", result.stderr)

                project = self.repo / f"project-{op}"
                lib = project / "lib"
                lib.mkdir(parents=True)
                sentinel = lib / "existing"
                sentinel.write_bytes(b"shared dependency\n")
                for jobs in ("-j1", "-j4"):
                    result = self.make(
                        "deps", "local", jobs, "-f", "Makefile", "-f", str(overrides),
                        f"PROJECT_DIR={project}", f"MISE_EXEC=sh {stub}", f"GOPATH={self.repo / 'gopath'}",
                    )
                    self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIn("unsupported BASE_CONTRACTS_COMMIT", result.stderr)
                    self.assertEqual(list(lib.iterdir()), [sentinel])
                    self.assertEqual(sentinel.read_bytes(), b"shared dependency\n")
                # Also reject a command-line Make override even when config/<network>/.env has the reviewed pin.
                self._setup_op(op)
                result = self.make(
                    "deps", "local", "-f", "Makefile", "-f", str(overrides),
                    f"PROJECT_DIR={project}", f"MISE_EXEC=sh {stub}", f"GOPATH={self.repo / 'gopath'}",
                    f"BASE_CONTRACTS_COMMIT={self.VERIFIER_PIN}",
                )
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("unsupported BASE_CONTRACTS_COMMIT", result.stderr)
                self.assertEqual(list(lib.iterdir()), [sentinel])
                self.assertEqual(sentinel.read_bytes(), b"shared dependency\n")

    def test_rejects_stale_or_missing_shared_contracts_checkout(self):
        overrides = self.repo / "offline-check.mk"
        overrides.write_text("bootstrap-mise deps-signer-tool: ; @true\n")
        for op in self.OPERATIONS:
            with self.subTest(op=op):
                self._setup_op(op)
                project = self.repo / f"stale-{op}"
                (project / "lib/contracts").mkdir(parents=True)
                # 1. Missing reviewed files in lib/contracts fails check-deps on every forge target.
                for target in ("check-deps", "build", "validate", "gen-validation-cb", "execute", "verify"):
                    result = self.make(
                        target, "local", "-f", "Makefile", "-f", str(overrides),
                        f"PROJECT_DIR={project}", "MISE_EXEC=true",
                        "CB_SENDER=0x0000000000000000000000000000000000009999",
                        "SIGNATURES=0x00",
                    )
                    self.assertNotEqual(result.returncode, 0, f"{op}/{target}: {result.stdout}{result.stderr}")
                    self.assertIn("base/contracts", result.stderr)

                # 2. Checkout with .git pointing at a wrong commit fails check-deps.
                contracts_dir = project / "lib/contracts"
                git_checkout = self.repo / f"stale-git-{op}" / "lib/contracts"
                git_checkout.mkdir(parents=True)
                self.assertEqual(run("git", "init", "-q", cwd=git_checkout).returncode, 0)
                (git_checkout / "README.md").write_text("wrong pin\n")
                self.assertEqual(run("git", "add", "README.md", cwd=git_checkout).returncode, 0)
                self.assertEqual(
                    run(
                        "git", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null",
                        "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                        "commit", "-qm", "wrong pin", cwd=git_checkout,
                    ).returncode,
                    0,
                )
                result = self.make(
                    "check-deps", "local", "-f", "Makefile", "-f", str(overrides),
                    f"PROJECT_DIR={git_checkout.parent.parent}",
                )
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("stale base/contracts checkout", result.stderr)

                # 3. Checkout without .git catches tampered direct and transitive imports.
                for rel in (
                    "interfaces/L1/IOptimismPortal2.sol",
                    "interfaces/L1/IProxyAdminOwnedBase.sol",
                    "interfaces/L1/IResourceMetering.sol",
                    "interfaces/L1/ISuperchainConfig.sol",
                    "interfaces/L1/ISystemConfig.sol",
                    "interfaces/L1/proofs/IAnchorStateRegistry.sol",
                    "interfaces/L1/proofs/IDisputeGame.sol",
                    "interfaces/L1/proofs/IDisputeGameFactory.sol",
                    "interfaces/L1/proofs/IInitializable.sol",
                    "interfaces/legacy/IAddressManager.sol",
                    "interfaces/universal/ICBMulticall.sol",
                    "interfaces/universal/IOwnable.sol",
                    "interfaces/universal/IProxyAdmin.sol",
                    "interfaces/universal/IReinitializableBase.sol",
                    "scripts/universal/IGnosisSafe.sol",
                    "scripts/universal/MultisigScript.sol",
                    "scripts/universal/Signatures.sol",
                    "scripts/universal/Simulation.sol",
                    "scripts/universal/StateDiff.sol",
                    "snapshots/semver-lock.json",
                    "src/libraries/Bytes.sol",
                    "src/libraries/Types.sol",
                    "src/libraries/bridge/LibUDT.sol",
                    "src/libraries/bridge/Types.sol",
                    "src/vendor/AddressAliasHelper.sol",
                ):
                    dst = contracts_dir / rel
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    src = ROOT / "active/evm/lib/contracts" / rel
                    if src.is_file():
                        shutil.copy2(src, dst)
                    else:
                        dst.write_text("// placeholder\n")
                (contracts_dir / "interfaces/L1/IOptimismPortal2.sol").write_text("// tampered\n")
                result = self.make(
                    "check-deps", "local", "-f", "Makefile", "-f", str(overrides),
                    f"PROJECT_DIR={project}",
                )
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("IOptimismPortal2.sol", result.stderr)

                # When real active/evm/lib/contracts is installed, also verify transitive tamper, dirty .git, and pass.
                real_contracts = ROOT / "active/evm/lib/contracts"
                if (real_contracts / "interfaces/L1/IOptimismPortal2.sol").is_file():
                    shutil.copy2(
                        real_contracts / "interfaces/L1/IOptimismPortal2.sol",
                        contracts_dir / "interfaces/L1/IOptimismPortal2.sol",
                    )
                    # Tampering a transitive import (ICBMulticall.sol) is also caught without .git.
                    (contracts_dir / "interfaces/universal/ICBMulticall.sol").write_text("// tampered\n")
                    result = self.make(
                        "check-deps", "local", "-f", "Makefile", "-f", str(overrides),
                        f"PROJECT_DIR={project}",
                    )
                    self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIn("ICBMulticall.sol", result.stderr)
                    shutil.copy2(
                        real_contracts / "interfaces/universal/ICBMulticall.sol",
                        contracts_dir / "interfaces/universal/ICBMulticall.sol",
                    )
                    shutil.copy2(ROOT / "active/evm/foundry.toml", project / "foundry.toml")
                    for extra_dep in ("forge-std", "solady"):
                        extra_src = ROOT / "active/evm/lib" / extra_dep / "src"
                        if extra_src.is_dir():
                            shutil.copytree(extra_src, project / "lib" / extra_dep / "src")
                    result = self.make(
                        "check-deps", "local", "-f", "Makefile", "-f", str(overrides),
                        f"PROJECT_DIR={project}",
                    )
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    # If real checkout has .git at the reviewed pin, a dirty tree is rejected.
                    if (real_contracts / ".git").exists():
                        dirty_project = self.repo / f"dirty-{op}"
                        shutil.copytree(real_contracts, dirty_project / "lib/contracts")
                        shutil.copy2(ROOT / "active/evm/foundry.toml", dirty_project / "foundry.toml")
                        (dirty_project / "lib/contracts/untracked.sol").write_text("// dirty\n")
                        result = self.make(
                            "check-deps", "local", "-f", "Makefile", "-f", str(overrides),
                            f"PROJECT_DIR={dirty_project}",
                        )
                        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                        self.assertIn("dirty base/contracts checkout", result.stderr)

    def test_sign_task_and_generated_signer_cmd_guard_stale_deps(self):
        overrides = self.repo / "offline-sign.mk"
        overrides.write_text(
            ".PHONY: bootstrap-mise checkout-signer-tool deps-signer-tool\n"
            "bootstrap-mise checkout-signer-tool deps-signer-tool: ; @true\n"
        )
        signer_dir = self.repo / "signer-tool"
        signer_dir.mkdir(exist_ok=True)
        marker = self.repo / "signer-launched"
        stub = self.repo / "stub-mise.sh"
        stub.write_text(f'#!/bin/sh\ncase "$1" in npm|forge) printf "%s\\n" "$*" > {marker} ;; esac\n')
        stub.chmod(0o755)
        for op in self.OPERATIONS:
            with self.subTest(op=op):
                self._setup_op(op)
                if marker.exists():
                    marker.unlink()
                stale_project = self.repo / f"stale-sign-{op}"
                (stale_project / "lib/contracts").mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / "active/evm/foundry.toml", stale_project / "foundry.toml")
                # 1. Task-local sign-task refuses stale/missing shared lib/contracts before launching UI.
                result = self.make(
                    "sign-task", "local", "-f", "Makefile", "-f", str(overrides),
                    f"PROJECT_DIR={stale_project}", f"MISE_EXEC=sh {stub}",
                )
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertFalse(marker.exists(), "sign-task launched UI despite stale lib/contracts")
                # 2. Generated signer command in gen-validation-cb uses the checked Forge wrapper.
                dry = self.make(
                    "gen-validation-cb", "local", "-n",
                    "CB_SENDER=0x0000000000000000000000000000000000009999",
                )
                self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
                self.assertIn("python3 ../../scripts/standby-task.py run-release-directory-forge --", dry.stdout)
                # 3. Replaying the generated signer command from active/evm (root/running signer UI path)
                # splits on whitespace just like task-signing-tool and fails on stale/missing lib/contracts.
                forge_cmd_tokens = [
                    "python3", "../../scripts/standby-task.py", "run-release-directory-forge", "--",
                    "sh", str(stub), "forge", "script", "--rpc-url", "http://127.0.0.1:1",
                    f"../../standby/evm/tasks/{op}/script/Dummy.s.sol:Dummy", "--sig", "sign(address[])", "[]",
                ]
                # Create a repo-relative project mirror at <repo>/active/evm with stale lib/contracts.
                active_evm = self.repo / "active/evm"
                if (active_evm / "lib").exists():
                    shutil.rmtree(active_evm / "lib")
                (active_evm / "lib/contracts").mkdir(parents=True, exist_ok=True)
                replay = run(*forge_cmd_tokens, cwd=active_evm, env=self.env)
                self.assertNotEqual(replay.returncode, 0, replay.stdout + replay.stderr)
                self.assertFalse(marker.exists(), "checked signer replay invoked forge despite stale lib/contracts")

    def test_remapping_and_config_overrides_are_refused(self):
        overrides = self.repo / "offline-remap.mk"
        overrides.write_text("bootstrap-mise: ; @true\n")
        # Build a clean non-symlinked project mirror with the real reviewed libs (contracts + forge-std + solady).
        project = self._copy_clean_pinned_project("active/evm")
        # Shadow directory with a redirected AddressAliasHelper.sol.
        shadow = self.repo / "shadow-contracts/src/vendor"
        shadow.mkdir(parents=True)
        forge_bin = run("mise", "-C", str(ROOT), "which", "forge", cwd=ROOT, env=self.env).stdout.strip()
        (shadow / "AddressAliasHelper.sol").write_text("// redirected\n")
        op = "release-directory-register"
        self._setup_op(op)
        # 1. FOUNDRY_REMAPPINGS env override is refused before Forge compiles.
        bad_env = dict(self.env)
        bad_env["FOUNDRY_REMAPPINGS"] = f"@base-contracts/src/vendor/={shadow}/"
        result = run(
            "make", "TASK_NETWORK=local", "build", "-f", "Makefile", "-f", str(overrides),
            f"PROJECT_DIR={project}", cwd=self.task, env=bad_env,
        )
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("FOUNDRY_REMAPPINGS", result.stderr)
        # 2. Local remappings.txt in project is refused.
        remappings_txt = project / "remappings.txt"
        remappings_txt.write_text(f"@base-contracts/src/vendor/={shadow}/\n")
        try:
            result = self.make("build", "local", "-f", "Makefile", "-f", str(overrides), f"PROJECT_DIR={project}")
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("remappings.txt", result.stderr)
        finally:
            remappings_txt.unlink()
        # 3. Redirected @base-contracts/ in foundry.toml is refused.
        orig_toml = (project / "foundry.toml").read_text()
        (project / "foundry.toml").write_text(orig_toml.replace("lib/contracts/", f"{shadow.parent.parent}/"))
        try:
            result = self.make("build", "local", "-f", "Makefile", "-f", str(overrides), f"PROJECT_DIR={project}")
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("remapping", result.stderr.lower())
        finally:
            (project / "foundry.toml").write_text(orig_toml)
        # 4. Direct CLI --remappings override to run-release-directory-forge is refused.
        cli_bad = run(
            "python3", str(self.repo / "scripts/standby-task.py"), "run-release-directory-forge", "--",
            forge_bin, "build",
            "--remappings", f"@base-contracts/src/vendor/={shadow}/",
            str(self.task / "script/ReleaseDirectoryRegister.s.sol"),
            cwd=project, env=self.env,
        )
        self.assertNotEqual(cli_bad.returncode, 0, cli_bad.stdout + cli_bad.stderr)
        self.assertIn("--remappings", cli_bad.stderr)
        # 4a. Other non-allowlisted flags (--remappings-env, --hardhat, -C) and launcher prefixes are refused.
        for bad_args, expected_err in (
            ([forge_bin, "build", "--remappings-env", "CUSTOM_REMAPS", str(self.task / "script/ReleaseDirectoryRegister.s.sol")], "--remappings-env"),
            ([forge_bin, "build", "--hardhat", str(self.task / "script/ReleaseDirectoryRegister.s.sol")], "--hardhat"),
            ([forge_bin, "build", "-C", str(shadow), str(self.task / "script/ReleaseDirectoryRegister.s.sol")], "-C"),
            (["mise", "exec", "foundry@other", "--", "forge", "build", str(self.task / "script/ReleaseDirectoryRegister.s.sol")], "launcher prefix"),
        ):
            bad_cli = run(
                "python3", str(self.repo / "scripts/standby-task.py"), "run-release-directory-forge", "--",
                *bad_args, cwd=project, env=self.env,
            )
            self.assertNotEqual(bad_cli.returncode, 0, bad_cli.stdout + bad_cli.stderr)
            self.assertIn(expected_err, bad_cli.stderr)
        # 4b. FOUNDRY_CONFIG env override is refused.
        cfg_env = dict(self.env)
        cfg_env["FOUNDRY_CONFIG"] = str(self.repo / "other-foundry.toml")
        cfg_bad = run(
            "python3", str(self.repo / "scripts/standby-task.py"), "run-release-directory-forge", "--",
            forge_bin, "build",
            str(self.task / "script/ReleaseDirectoryRegister.s.sol"),
            cwd=project, env=cfg_env,
        )
        self.assertNotEqual(cfg_bad.returncode, 0, cfg_bad.stdout + cfg_bad.stderr)
        self.assertIn("FOUNDRY_CONFIG", cfg_bad.stderr)
        # 4c. Rogue auto-detected remapping from another lib/ directory is refused by forge remappings check.
        rogue_lib = project / "lib/scripts"
        (rogue_lib / "src").mkdir(parents=True)
        (rogue_lib / "src/Shadow.sol").write_text("// shadow\n")
        try:
            rogue_bad = run(
                "python3", str(self.repo / "scripts/standby-task.py"), "run-release-directory-forge", "--",
                forge_bin, "build",
                str(self.task / "script/ReleaseDirectoryRegister.s.sol"),
                cwd=project, env=self.env,
            )
            self.assertNotEqual(rogue_bad.returncode, 0, rogue_bad.stdout + rogue_bad.stderr)
            self.assertIn("forge remappings", rogue_bad.stderr)
        finally:
            shutil.rmtree(rogue_lib)
        # 5. Clean canonical config passes run-release-directory-forge build.
        clean = run(
            "python3", str(self.repo / "scripts/standby-task.py"), "run-release-directory-forge", "--",
            forge_bin, "build",
            str(self.task / "script/ReleaseDirectoryRegister.s.sol"),
            cwd=project, env=self.env,
        )
        self.assertEqual(clean.returncode, 0, clean.stdout + clean.stderr)
        # 6. Python 3.9/3.10 fallback foundry.toml parser (when tomllib is unavailable) parses canonical config and catches edits.
        import importlib.util
        spec = importlib.util.spec_from_file_location("standby_task_mod", self.repo / "scripts/standby-task.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        parsed = mod._parse_foundry_default_profile_fallback(orig_toml, project / "foundry.toml")
        self.assertEqual(parsed["libs"], ["lib"])
        self.assertIs(parsed["auto_detect_solc"], True)
        self.assertIn("@base-contracts/=lib/contracts/", parsed["remappings"])
        bad_toml = orig_toml.replace("libs = ['lib']", "libs = ['other']")
        self.assertEqual(mod._parse_foundry_default_profile_fallback(bad_toml, project / "foundry.toml")["libs"], ["other"])
        solc_toml = orig_toml.replace("auto_detect_solc = true", 'auto_detect_solc = true\nsolc = "/tmp/fake-solc"')
        self.assertEqual(mod._parse_foundry_default_profile_fallback(solc_toml, project / "foundry.toml")["solc"], "/tmp/fake-solc")
        with self.assertRaises(ValueError):
            mod._parse_foundry_default_profile_fallback('profile.default.solc = "/tmp/fake"\n' + orig_toml, project / "foundry.toml")
        with self.assertRaises(ValueError):
            mod._parse_foundry_default_profile_fallback(orig_toml.replace("libs = ['lib']", '"libs" = ["other"]'), project / "foundry.toml")

    def _copy_clean_pinned_project(self, name):
        real_lib = ROOT / "active/evm/lib"
        required_roots = (
            real_lib / "contracts/interfaces/L1/IOptimismPortal2.sol",
            real_lib / "forge-std/src/Script.sol",
            real_lib / "solady/src/utils/LibSort.sol",
        )
        if not all(path.is_file() for path in required_roots):
            self.skipTest("requires installed active/evm/lib dependencies")
        project = self.repo / name
        if project.exists():
            shutil.rmtree(project)
        (project / "lib").mkdir(parents=True, exist_ok=True)
        ignore_git = shutil.ignore_patterns(".git", "out", "cache", "broadcast", "test")
        for dep in ("contracts", "forge-std", "solady"):
            src_dep = real_lib / dep
            dst_dep = project / "lib" / dep
            if dep == "contracts":
                for subdir in ("interfaces", "scripts/universal", "snapshots", "src/libraries", "src/vendor"):
                    src_sub = src_dep / subdir
                    if src_sub.is_dir():
                        shutil.copytree(src_sub, dst_dep / subdir, ignore=ignore_git)
            else:
                shutil.copytree(src_dep / "src", dst_dep / "src", ignore=ignore_git)
        shutil.copy2(ROOT / "active/evm/foundry.toml", project / "foundry.toml")
        return project

    def test_substitute_compiler_and_config_overrides_are_refused(self):
        project = self._copy_clean_pinned_project("compiler-check")
        forge_bin = run("mise", "-C", str(ROOT), "which", "forge", cwd=ROOT, env=self.env).stdout.strip()
        compiler_marker = self.repo / "substitute-solc-ran"
        fake_solc = self.repo / "fake-solc.sh"
        fake_solc.write_text(
            "#!/bin/sh\n"
            f'printf "%s\\n" "$*" >> "{compiler_marker}"\n'
            'if [ "$1" = "--version" ]; then\n'
            '  echo "solc, the solidity compiler commandline interface"\n'
            '  echo "Version: 0.8.15+commit.e14f2714.Linux.g++"\n'
            "  exit 0\n"
            "fi\n"
            "exit 1\n"
        )
        fake_solc.chmod(0o755)
        orig_toml = (project / "foundry.toml").read_text()
        for op, script_name in (
            ("release-directory-register", "ReleaseDirectoryRegister.s.sol"),
            ("release-directory-disable", "ReleaseDirectoryDisable.s.sol"),
        ):
            with self.subTest(op=op):
                self._setup_op(op)
                if compiler_marker.exists():
                    compiler_marker.unlink()
                # 1. Local foundry.toml solc override must be refused before Forge invokes it.
                (project / "foundry.toml").write_text(
                    orig_toml.replace("auto_detect_solc = true", f'auto_detect_solc = true\nsolc = "{fake_solc}"')
                )
                try:
                    res = run(
                        "python3", str(self.repo / "scripts/standby-task.py"), "run-release-directory-forge", "--",
                        forge_bin, "build", str(self.task / "script" / script_name),
                        cwd=project, env=self.env,
                    )
                    self.assertNotEqual(res.returncode, 0, res.stdout + res.stderr)
                    self.assertFalse(compiler_marker.exists(), "wrapper let Forge invoke substitute solc from foundry.toml")
                    self.assertIn("solc", res.stderr.lower())
                finally:
                    (project / "foundry.toml").write_text(orig_toml)
                # 2. solc_version, auto_detect_solc=false, and ffi=true overrides in foundry.toml are refused.
                for snippet, expected_err in (
                    ('solc_version = "0.8.30"', "solc"),
                    ("auto_detect_solc = false", "auto_detect_solc"),
                    ("ffi = true", "ffi"),
                ):
                    patched = orig_toml.replace("auto_detect_solc = true", snippet) if "auto_detect_solc" in snippet else orig_toml.replace("auto_detect_solc = true", f"auto_detect_solc = true\n{snippet}")
                    (project / "foundry.toml").write_text(patched)
                    try:
                        res = run(
                            "python3", str(self.repo / "scripts/standby-task.py"), "run-release-directory-forge", "--",
                            forge_bin, "build", str(self.task / "script" / script_name),
                            cwd=project, env=self.env,
                        )
                        self.assertNotEqual(res.returncode, 0, res.stdout + res.stderr)
                        self.assertIn(expected_err, res.stderr.lower())
                    finally:
                        (project / "foundry.toml").write_text(orig_toml)
                # 3. FOUNDRY_SOLC_VERSION env override and --use CLI flag are refused.
                bad_env = dict(self.env, FOUNDRY_SOLC_VERSION="0.8.30")
                env_res = run(
                    "python3", str(self.repo / "scripts/standby-task.py"), "run-release-directory-forge", "--",
                    forge_bin, "build", str(self.task / "script" / script_name),
                    cwd=project, env=bad_env,
                )
                self.assertNotEqual(env_res.returncode, 0, env_res.stdout + env_res.stderr)
                self.assertIn("FOUNDRY_SOLC_VERSION", env_res.stderr)
                use_res = run(
                    "python3", str(self.repo / "scripts/standby-task.py"), "run-release-directory-forge", "--",
                    forge_bin, "build", "--use", "0.8.30", str(self.task / "script" / script_name),
                    cwd=project, env=self.env,
                )
                self.assertNotEqual(use_res.returncode, 0, use_res.stdout + use_res.stderr)
                self.assertIn("--use", use_res.stderr)
                # 4. Canonical config compiles cleanly with pinned Solc 0.8.15.
                ok = run(
                    "python3", str(self.repo / "scripts/standby-task.py"), "run-release-directory-forge", "--",
                    forge_bin, "build", str(self.task / "script" / script_name),
                    cwd=project, env=self.env,
                )
                self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
                contract_name = script_name[:-6]
                artifact = json.loads((project / "out" / script_name / f"{contract_name}.json").read_text())
                compiler_version = json.loads(artifact["rawMetadata"])["compiler"]["version"]
                self.assertTrue(compiler_version.startswith("0.8.15+"), compiler_version)

    def test_symlinked_or_modified_forge_std_and_solady_are_refused(self):
        project = self._copy_clean_pinned_project("dep-closure-check")
        forge_bin = run("mise", "-C", str(ROOT), "which", "forge", cwd=ROOT, env=self.env).stdout.strip()
        # Prepare an external copy of forge-std with a harmless marker in src/Script.sol.
        ext_forge_std_mod = self.repo / "ext-forge-std-mod"
        shutil.copytree(project / "lib/forge-std", ext_forge_std_mod)
        script_sol = ext_forge_std_mod / "src/Script.sol"
        script_sol.write_text(script_sol.read_text() + "\n// harmless marker\n")
        ext_forge_std_clean = self.repo / "ext-forge-std-clean"
        shutil.copytree(project / "lib/forge-std", ext_forge_std_clean)
        backup_forge_std = self.repo / "backup-forge-std"
        shutil.copytree(project / "lib/forge-std", backup_forge_std)
        for op, script_name in (
            ("release-directory-register", "ReleaseDirectoryRegister.s.sol"),
            ("release-directory-disable", "ReleaseDirectoryDisable.s.sol"),
        ):
            with self.subTest(op=op):
                self._setup_op(op)
                # 1. Symlinked lib/forge-std pointing to a modified Script.sol must be refused.
                shutil.rmtree(project / "lib/forge-std")
                os.symlink(ext_forge_std_mod, project / "lib/forge-std")
                try:
                    res = run(
                        "python3", str(self.repo / "scripts/standby-task.py"), "run-release-directory-forge", "--",
                        forge_bin, "build", str(self.task / "script" / script_name),
                        cwd=project, env=self.env,
                    )
                    self.assertNotEqual(res.returncode, 0, "symlinked modified forge-std compiled through wrapper")
                finally:
                    (project / "lib/forge-std").unlink()
                    shutil.copytree(backup_forge_std, project / "lib/forge-std")
                # 2. Even an unmodified symlink leaving project/lib/forge-std must be refused.
                shutil.rmtree(project / "lib/forge-std")
                os.symlink(ext_forge_std_clean, project / "lib/forge-std")
                try:
                    res = run(
                        "python3", str(self.repo / "scripts/standby-task.py"), "run-release-directory-forge", "--",
                        forge_bin, "build", str(self.task / "script" / script_name),
                        cwd=project, env=self.env,
                    )
                    self.assertNotEqual(res.returncode, 0, "symlinked forge-std outside pin was accepted")
                finally:
                    (project / "lib/forge-std").unlink()
                    shutil.copytree(backup_forge_std, project / "lib/forge-std")
                # 3. Single-file symlink inside lib/forge-std/src/Script.sol escaping pin is refused.
                (project / "lib/forge-std/src/Script.sol").unlink()
                os.symlink(ext_forge_std_clean / "src/Script.sol", project / "lib/forge-std/src/Script.sol")
                try:
                    res = run(
                        "python3", str(self.repo / "scripts/standby-task.py"), "run-release-directory-forge", "--",
                        forge_bin, "build", str(self.task / "script" / script_name),
                        cwd=project, env=self.env,
                    )
                    self.assertNotEqual(res.returncode, 0, "symlinked Script.sol outside pin was accepted")
                finally:
                    (project / "lib/forge-std/src/Script.sol").unlink()
                    shutil.copy2(backup_forge_std / "src/Script.sol", project / "lib/forge-std/src/Script.sol")
                # 4. In-place modified lib/forge-std/src/Script.sol is refused by digest manifest.
                orig_script = (project / "lib/forge-std/src/Script.sol").read_text()
                (project / "lib/forge-std/src/Script.sol").write_text(orig_script + "\n// tampered\n")
                try:
                    res = run(
                        "python3", str(self.repo / "scripts/standby-task.py"), "run-release-directory-forge", "--",
                        forge_bin, "build", str(self.task / "script" / script_name),
                        cwd=project, env=self.env,
                    )
                    self.assertNotEqual(res.returncode, 0, res.stdout + res.stderr)
                    self.assertIn("Script.sol", res.stderr)
                finally:
                    (project / "lib/forge-std/src/Script.sol").write_text(orig_script)
                # 5. In-place modified lib/solady/src/utils/LibSort.sol is refused by digest manifest.
                libsort = project / "lib/solady/src/utils/LibSort.sol"
                orig_libsort = libsort.read_text()
                libsort.write_text(orig_libsort + "\n// tampered\n")
                try:
                    res = run(
                        "python3", str(self.repo / "scripts/standby-task.py"), "run-release-directory-forge", "--",
                        forge_bin, "build", str(self.task / "script" / script_name),
                        cwd=project, env=self.env,
                    )
                    self.assertNotEqual(res.returncode, 0, res.stdout + res.stderr)
                    self.assertIn("LibSort.sol", res.stderr)
                finally:
                    libsort.write_text(orig_libsort)
                # 6. Symlinked lib/contracts escaping pin is also refused.
                ext_contracts = self.repo / f"ext-contracts-{op}"
                if ext_contracts.exists():
                    shutil.rmtree(ext_contracts)
                shutil.move(str(project / "lib/contracts"), str(ext_contracts))
                os.symlink(ext_contracts, project / "lib/contracts")
                try:
                    res = run(
                        "python3", str(self.repo / "scripts/standby-task.py"), "run-release-directory-forge", "--",
                        forge_bin, "build", str(self.task / "script" / script_name),
                        cwd=project, env=self.env,
                    )
                    self.assertNotEqual(res.returncode, 0, "symlinked lib/contracts outside pin was accepted")
                finally:
                    (project / "lib/contracts").unlink()
                    shutil.move(str(ext_contracts), str(project / "lib/contracts"))

    def test_prepare_rejects_invalid_inputs_and_record_state_diff(self):
        bad_cases = [
            ("release-directory-register", {"BASE_CONTRACTS_COMMIT": self.VERIFIER_PIN}, "unsupported BASE_CONTRACTS_COMMIT"),
            ("release-directory-register", {"RELEASE_DIRECTORY": "0x" + "00" * 20}, "RELEASE_DIRECTORY"),
            ("release-directory-register", {"RELEASE_TARGET": "0x" + "00" * 20}, "RELEASE_TARGET"),
            ("release-directory-register", {"RELEASE_RUNTIME_CODE_HASH": "0x" + "00" * 32}, "RELEASE_RUNTIME_CODE_HASH"),
            ("release-directory-register", {"ACTIVATION_TIME": "0"}, "ACTIVATION_TIME"),
            ("release-directory-register", {"ACTIVATION_TIME": str(2**64)}, "ACTIVATION_TIME"),
            ("release-directory-register", {"SAFE_NONCE": "-1"}, "SAFE_NONCE"),
            ("release-directory-register", {"RECORD_STATE_DIFF": "true"}, "injected by the signer tool"),
            ("release-directory-register", {"UNEXPECTED_KEY": "1"}, "unexpected task inputs"),
            ("release-directory-disable", {"BASE_CONTRACTS_COMMIT": self.VERIFIER_PIN}, "unsupported BASE_CONTRACTS_COMMIT"),
            ("release-directory-disable", {"RELEASE_TARGET": "0x1234"}, "RELEASE_TARGET"),
        ]
        for op, overrides, expected in bad_cases:
            with self.subTest(op=op, overrides=overrides):
                self._setup_op(op, overrides)
                result = self.make("prepare", "local")
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(expected, result.stderr)

    def test_gen_validation_skips_origin_and_archive_is_lossless(self):
        for op in self.OPERATIONS:
            with self.subTest(op=op):
                source = ROOT / "standby/evm/tasks" / op
                self.task = self.repo / "standby/evm/tasks" / op
                if self.task.exists():
                    shutil.rmtree(self.task)
                copy_canonical_task(source, self.task)
                result = run("git", "add", ".", cwd=self.repo)
                self.assertEqual(result.returncode, 0, result.stderr)
                result = run(
                    "git", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null",
                    "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                    "commit", "-qm", f"canonical {op}", cwd=self.repo,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                run("git", "update-ref", "refs/remotes/origin/main", "HEAD", cwd=self.repo)
                self._setup_op(op)
                result = self.make(
                    "gen-validation-cb", "local", "-n",
                    "CB_SENDER=0x0000000000000000000000000000000000009999",
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("standby-task.py skip-origin", result.stdout)
                self.assertIn("base-signer.json", result.stdout)
                self.finalize()
                before = self.snapshot()
                result = self.make("archive-task", "local", "TASK_DATE=2026-11-24")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                archived = self.repo / f"archive/evm/2026-11-24-{op}"
                self.assertEqual(
                    self.snapshot(),
                    {name: data for name, data in before.items() if name.split("/")[0] not in INVOCATION_DIRS},
                )
                for name, data in before.items():
                    self.assertEqual((archived / name).read_bytes(), data, name)

if __name__ == "__main__":
    unittest.main()
