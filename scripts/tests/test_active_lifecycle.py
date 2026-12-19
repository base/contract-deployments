import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
TASK = "2026-10-20-example"
TX = "0x" + "ab" * 32


def run(*args, cwd, env=None):
    return subprocess.run(args, cwd=cwd, env=env, text=True, capture_output=True)


class ActiveLifecycleFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        for name in (
            "Makefile",
            "Multisig.mk",
            "scripts/TaskNetwork.mk",
            "scripts/Active.mk",
            "scripts/Standby.mk",
            "scripts/new-task.py",
            "scripts/task-status.py",
            "scripts/task-status.schema.json",
            "scripts/standby-task.py",
            "scripts/archive-task.py",
            "scripts/validation-drift.py",
            "active/evm/foundry.toml",
        ):
            target = self.repo / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, target)
        shutil.copytree(ROOT / "scripts/ops", self.repo / "scripts/ops", ignore=shutil.ignore_patterns("__pycache__"))
        (self.repo / "config").mkdir()
        (self.repo / "config/local.env").write_text("L1_RPC_URL=http://127.0.0.1:1\nLEDGER_ACCOUNT=0\n")
        (self.repo / "config/other.env").write_text("L1_RPC_URL=http://127.0.0.1:2\nLEDGER_ACCOUNT=1\n")
        self.env = dict(os.environ)
        self.env.pop("TASK_NETWORK", None)
        self.git("init", "-qb", "main")
        self.git("add", ".")
        self.git_commit("fixture")
        self.task = self.repo / "active/evm/tasks" / TASK

    def git(self, *args):
        result = run("git", *args, cwd=self.repo)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def git_commit(self, message):
        return self.git(
            "-c", "commit.gpgsign=false",
            "-c", "core.hooksPath=/dev/null",
            "-c", "user.name=Fixture",
            "-c", "user.email=fixture@example.invalid",
            "commit", "-qm", message,
        )

    def scaffold(self, *inputs):
        result = run("make", "new-task", *inputs, cwd=self.repo, env=self.env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def make_task(self, target=None, network="local", *extra, env=None):
        args = ["make"]
        if network is not None:
            args.append(f"TASK_NETWORK={network}")
        if target:
            args.append(target)
        args.extend(extra)
        return run(*args, cwd=self.task, env=env if env is not None else self.env)

    def snapshot_repo(self):
        return {
            str(p.relative_to(self.repo)): p.read_bytes()
            for p in self.repo.rglob("*")
            if p.is_file() and ".git" not in p.parts
        }

    def finalize_network(self, network="local", state="EXECUTED"):
        config = self.task / "config" / network
        (config / "README.md").write_text(f"# {TASK}\n\nStatus: {state}\n")
        (config / "validations").mkdir(exist_ok=True)
        (config / "validations/base-signer.json").write_text('{"final":true}\n')
        status_path = self.task / "status.json"
        data = json.loads(status_path.read_text())
        executed = "EXECUTED" in state
        data["networks"][network].update(
            step="executed" if executed else "canceled",
            executed_tx=TX if executed else None,
        )
        status_path.write_text(json.dumps(data, indent=2) + "\n")


class ActiveMakefileGuards(ActiveLifecycleFixture):
    def setUp(self):
        super().setUp()
        self.scaffold("TASK_SLUG=example", "TASK_DATE=2026-10-20", "TASK_NETWORK=local")

    def test_scaffold_uses_active_mk_and_adds_second_network(self):
        makefile = (self.task / "Makefile").read_text()
        self.assertIn("scripts/Active.mk", makefile)
        self.scaffold(f"TASK_ID={TASK}", "TASK_NETWORK=other")
        result = run("python3", "-B", str(self.repo / "scripts/task-status.py"), "check", "--repo", str(self.repo), cwd=self.repo)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_requires_command_line_task_network(self):
        env_with_network = {**self.env, "TASK_NETWORK": "local"}
        for target in ("help", "forge-deps", "archive-task"):
            with self.subTest(target=target):
                missing = self.make_task(target, None)
                self.assertNotEqual(missing.returncode, 0)
                self.assertIn("command line", missing.stderr)
                exported = self.make_task(target, None, env=env_with_network)
                self.assertNotEqual(exported.returncode, 0)
                self.assertIn("command line", exported.stderr)

    def test_rejects_invalid_task_network_characters(self):
        for bad in ("", "Bad", "../escape", "local other", "local_net"):
            with self.subTest(bad=bad):
                result = self.make_task("help", bad)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("invalid TASK_NETWORK", result.stderr)

    def test_rejects_reserved_network_env_snapshot(self):
        reserved = self.task / "config/local/network.env"
        reserved.write_bytes((self.repo / "config/local.env").read_bytes())
        result = self.make_task("help", "local")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("network.env is reserved for the archive snapshot", result.stderr)

    def test_resolves_shared_and_local_project_dir_and_variables(self):
        probe = self.repo / "probe.mk"
        probe.write_text(
            ".PHONY: print-vars\n"
            "print-vars:\n"
            "\t@printf 'PROJECT_DIR=%s\\nRPC_URL=%s\\nVALIDATIONS_DIR=%s\\nTASK_ORIGIN_DIR=%s\\nSIGNATURE_DIR=%s\\n' "
            "'$(PROJECT_DIR)' '$(RPC_URL)' '$(VALIDATIONS_DIR)' '$(TASK_ORIGIN_DIR)' '$(SIGNATURE_DIR)'\n"
        )
        result = self.make_task("print-vars", "local", "-f", "Makefile", "-f", str(probe))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        values = dict(line.split("=", 1) for line in result.stdout.strip().splitlines())
        self.assertEqual(Path(values["PROJECT_DIR"]).resolve(), (self.repo / "active/evm").resolve())
        self.assertEqual(values["RPC_URL"], "http://127.0.0.1:1")
        self.assertEqual(Path(values["VALIDATIONS_DIR"]).resolve(), (self.task / "config/local/validations").resolve())
        self.assertEqual(Path(values["TASK_ORIGIN_DIR"]).resolve(), (self.task / "config/local").resolve())
        self.assertEqual(Path(values["SIGNATURE_DIR"]).resolve(), (self.task / "signatures/local").resolve())

        (self.task / "foundry.toml").write_text("[profile.default]\n")
        local_result = self.make_task("print-vars", "local", "-f", "Makefile", "-f", str(probe))
        self.assertEqual(local_result.returncode, 0, local_result.stdout + local_result.stderr)
        local_values = dict(line.split("=", 1) for line in local_result.stdout.strip().splitlines())
        self.assertEqual(Path(local_values["PROJECT_DIR"]).resolve(), self.task.resolve())

    def test_exported_rpc_url_does_not_override_l1_rpc_url(self):
        probe = self.repo / "probe-rpc.mk"
        probe.write_text(".PHONY: print-rpc\nprint-rpc:\n\t@printf '%s\\n' '$(RPC_URL)'\n")
        env_with_rpc = {**self.env, "RPC_URL": "http://ambient.invalid:9999"}
        result = self.make_task("print-rpc", "local", "-f", "Makefile", "-f", str(probe), env=env_with_rpc)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.strip(), "http://127.0.0.1:1")


class ActiveArchiveTask(ActiveLifecycleFixture):
    def setUp(self):
        super().setUp()
        self.scaffold("TASK_SLUG=example", "TASK_DATE=2026-10-20", "TASK_NETWORK=local")
        self.scaffold(f"TASK_ID={TASK}", "TASK_NETWORK=other")
        self.git("add", ".")
        self.git_commit("add active task")

    def archive_root(self, *extra):
        return run("make", "archive-task", *extra, cwd=self.repo, env=self.env)

    def test_refuses_missing_or_invalid_task_id_non_interactively(self):
        cases = [
            ([], "TASK_ID is required"),
            (["TASK_ID=../escape"], "invalid TASK_ID"),
            (["TASK_ID=Bad"], "invalid TASK_ID"),
            (["TASK_ID=2026-02-30-bad"], "invalid TASK_ID"),
            (["TASK_ID=2026-10-20-missing"], "no such active task"),
        ]
        for args, message in cases:
            with self.subTest(args=args):
                before = self.snapshot_repo()
                result = self.archive_root(*args)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stdout + result.stderr)
                self.assertEqual(self.snapshot_repo(), before)

    def test_refuses_pending_network_without_moving_files(self):
        self.finalize_network("local", "EXECUTED")
        before = self.snapshot_repo()
        result = self.archive_root(f"TASK_ID={TASK}")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("network other is not finalized", result.stderr)
        self.assertEqual(self.snapshot_repo(), before)

        in_dir = self.make_task("archive-task", "local")
        self.assertNotEqual(in_dir.returncode, 0)
        self.assertIn("network other is not finalized", in_dir.stderr)
        self.assertEqual(self.snapshot_repo(), before)

    def test_refuses_existing_destination_and_shared_records(self):
        self.finalize_network("local", "EXECUTED")
        self.finalize_network("other", "CANCELED")

        existing = self.repo / "archive/evm" / TASK
        existing.mkdir(parents=True)
        before = self.snapshot_repo()
        result = self.archive_root(f"TASK_ID={TASK}")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("destination already exists", result.stderr)
        self.assertEqual(self.snapshot_repo(), before)
        shutil.rmtree(existing)

        shared_records = self.repo / "active/evm/records"
        shared_records.mkdir(parents=True)
        result = self.archive_root(f"TASK_ID={TASK}")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("active/evm/records", result.stderr)
        self.assertTrue(self.task.is_dir())
        shutil.rmtree(shared_records)

    def test_refuses_ephemeral_build_directories(self):
        self.finalize_network("local", "EXECUTED")
        self.finalize_network("other", "CANCELED")
        for dirname in ("lib", "out", "cache"):
            with self.subTest(dirname=dirname):
                ephemeral = self.task / dirname
                ephemeral.mkdir()
                (ephemeral / "artifact").write_text("temp\n")
                before = self.snapshot_repo()
                result = self.archive_root(f"TASK_ID={TASK}")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(
                    "clean local build/dependency directories (lib, out, cache) before archiving",
                    result.stderr,
                )
                self.assertEqual(self.snapshot_repo(), before)
                shutil.rmtree(ephemeral)

    def test_refuses_preexisting_network_env_from_repo_root(self):
        self.finalize_network("local", "EXECUTED")
        self.finalize_network("other", "CANCELED")
        reserved = self.task / "config/local/network.env"
        reserved.write_bytes((self.repo / "config/local.env").read_bytes())
        before = self.snapshot_repo()
        result = self.archive_root(f"TASK_ID={TASK}")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("network.env is reserved for the archive snapshot", result.stderr)
        self.assertEqual(self.snapshot_repo(), before)

    def test_archive_from_repo_root_snapshots_foundry_and_network_envs(self):
        self.finalize_network("local", "[EXECUTED](https://example.invalid/tx/1)")
        self.finalize_network("other", "CANCELED https://example.invalid/cancel")
        self.git("add", ".")
        self.git_commit("finalize task")
        before_task = {
            p.relative_to(self.task).as_posix(): p.read_bytes()
            for p in self.task.rglob("*")
            if p.is_file()
        }

        result = self.archive_root(f"TASK_ID={TASK}")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.task.exists())
        archived = self.repo / "archive/evm" / TASK
        self.assertTrue(archived.is_dir())
        for rel, data in before_task.items():
            self.assertEqual((archived / rel).read_bytes(), data, rel)
        self.assertEqual(
            (archived / "foundry.toml").read_bytes(),
            (self.repo / "active/evm/foundry.toml").read_bytes(),
        )
        for net in ("local", "other"):
            self.assertEqual(
                (archived / "config" / net / "network.env").read_bytes(),
                (self.repo / "config" / f"{net}.env").read_bytes(),
            )
        status_lines = self.git("status", "--porcelain").stdout.splitlines()
        self.assertIn(f"A  archive/evm/{TASK}/foundry.toml", status_lines)
        for net in ("local", "other"):
            self.assertIn(f"A  archive/evm/{TASK}/config/{net}/network.env", status_lines)
        self.assertFalse(any(line.startswith("?? ") for line in status_lines), status_lines)
        # Running make inside the archived task must be refused because network.env exists.
        blocked = run("make", "TASK_NETWORK=local", "help", cwd=archived, env=self.env)
        self.assertNotEqual(blocked.returncode, 0)
        self.assertIn("network.env is reserved for the archive snapshot", blocked.stderr)

    def test_archive_from_task_dir_preserves_task_local_foundry_toml(self):
        custom_toml = b'[profile.default]\nsolc_version = "0.8.20"\n'
        (self.task / "foundry.toml").write_bytes(custom_toml)
        self.finalize_network("local", "EXECUTED")
        self.finalize_network("other", "CANCELED")
        self.git("add", ".")
        self.git_commit("finalize local foundry task")

        result = self.make_task("archive-task", "local")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.task.exists())
        archived = self.repo / "archive/evm" / TASK
        self.assertEqual((archived / "foundry.toml").read_bytes(), custom_toml)
        for net in ("local", "other"):
            self.assertTrue((archived / "config" / net / "network.env").is_file())


if __name__ == "__main__":
    unittest.main()
