import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts.ops import archive
from scripts.tests.helpers import ROOT, copy_ops_fixture

TASK = "2026-10-20-example"
TX = "0x" + "ab" * 32


def run(*args, cwd, env=None):
    return subprocess.run(args, cwd=cwd, env=env, text=True, capture_output=True)


class ActiveLifecycleFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        copy_ops_fixture(self.repo)
        shutil.copy2(ROOT / ".gitignore", self.repo / ".gitignore")
        (self.repo / "config").mkdir()
        (self.repo / "config/local.env").write_text("L1_RPC_URL=http://127.0.0.1:1\nLEDGER_ACCOUNT=0\n")
        (self.repo / "config/other.env").write_text("L1_RPC_URL=http://127.0.0.1:2\nLEDGER_ACCOUNT=1\n")
        self.env = dict(os.environ)
        self.env.pop("TASK_NETWORK", None)
        self.env.pop("TASK_ID", None)
        self.git("init", "-qb", "main")
        self.git("add", ".")
        self.git_commit("fixture")
        self.task = self.repo / "active/evm/tasks" / TASK
        self.scaffold("TASK_SLUG=example", "TASK_DATE=2026-10-20", "TASK_NETWORK=local")
        self.scaffold(f"TASK_ID={TASK}", "TASK_NETWORK=other")
        self.git("add", ".")
        self.git_commit("add active task")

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

    def archive_root(self, *extra, env=None):
        return run("make", "archive-task", *extra, cwd=self.repo, env=self.env if env is None else env)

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


class ActiveArchiveTask(ActiveLifecycleFixture):
    def test_refuses_missing_or_invalid_task_id_non_interactively(self):
        cases = [
            ([], "TASK_ID is required on the command line"),
            (["TASK_ID="], "TASK_ID is required"),
            (["TASK_ID=../escape"], "invalid TASK_ID"),
            (["TASK_ID=-foo"], "invalid TASK_ID"),
            (["TASK_ID=`touch shell-injected`"], "invalid TASK_ID"),
            (["TASK_ID=$$(touch shell-injected)"], "invalid TASK_ID"),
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
        before = self.snapshot_repo()
        result = self.archive_root(env=dict(self.env, TASK_ID=TASK))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("TASK_ID is required on the command line", result.stdout + result.stderr)
        self.assertEqual(self.snapshot_repo(), before)
        self.assertFalse((self.repo / "shell-injected").exists())
        before = self.snapshot_repo()
        result = self.archive_root(f"TASK_ID={TASK}", env=dict(self.env, STANDBY_TASK_DIR="/tmp/hijack"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not finalized", result.stderr)
        self.assertEqual(self.snapshot_repo(), before)

    def test_bare_make_at_repo_root_does_not_archive_or_bypass_task_id_guard(self):
        self.finalize_network("local", "EXECUTED")
        self.finalize_network("other", "CANCELED")
        self.git("add", ".")
        self.git_commit("finalize both")
        before = self.snapshot_repo()
        env_with_id = dict(self.env, TASK_ID=TASK)
        result = run("make", cwd=self.repo, env=env_with_id)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Root targets:", result.stdout)
        self.assertEqual(self.snapshot_repo(), before)
        self.assertTrue(self.task.is_dir())
        result = run("make", ".DEFAULT_GOAL=archive-task", cwd=self.repo, env=env_with_id)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("TASK_ID is required on the command line", result.stdout + result.stderr)
        self.assertEqual(self.snapshot_repo(), before)
        self.assertTrue(self.task.is_dir())

    def test_refuses_running_from_active_task_subdirectory(self):
        self.finalize_network("local", "EXECUTED")
        self.finalize_network("other", "CANCELED")
        self.git("add", ".")
        self.git_commit("finalize both")
        before = self.snapshot_repo()
        result = run(
            "make", "TASK_NETWORK=local", "archive-task", f"TASK_ID={TASK}",
            cwd=self.task, env=self.env,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("run from the repository root", result.stdout + result.stderr)
        self.assertEqual(self.snapshot_repo(), before)

    def test_refuses_pending_network_without_moving_files(self):
        self.finalize_network("local", "EXECUTED")
        self.git("add", ".")
        self.git_commit("finalize local only")
        before = self.snapshot_repo()
        result = self.archive_root(f"TASK_ID={TASK}")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("network other is not finalized", result.stderr)
        self.assertEqual(self.snapshot_repo(), before)

    def test_refuses_existing_destination_and_shared_records(self):
        self.finalize_network("local", "EXECUTED")
        self.finalize_network("other", "CANCELED")
        self.git("add", ".")
        self.git_commit("finalize both")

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

    def test_refuses_uncommitted_destination_git_state(self):
        self.finalize_network("local", "EXECUTED")
        self.finalize_network("other", "CANCELED")
        historical = self.repo / "archive/evm" / TASK / "README.md"
        historical.parent.mkdir(parents=True)
        historical.write_text("# historical archive\n")
        self.git("add", ".")
        self.git_commit("finalize and add historical archive")
        # Staged deletion removes archive/evm/<TASK> from disk while keeping git index state.
        self.git("rm", "-rf", f"archive/evm/{TASK}")
        self.assertFalse((self.repo / "archive/evm" / TASK).exists())
        before = self.snapshot_repo()
        result = self.archive_root(f"TASK_ID={TASK}")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("destination has existing or uncommitted git state", result.stderr)
        self.assertEqual(self.snapshot_repo(), before)
        self.assertTrue(self.task.is_dir())

    def test_refuses_ephemeral_build_directories(self):
        self.finalize_network("local", "EXECUTED")
        self.finalize_network("other", "CANCELED")
        self.git("add", ".")
        self.git_commit("finalize both")
        for dirname in ("lib", ".deps", "out", "cache", "broadcast"):
            with self.subTest(dirname=dirname):
                ephemeral = self.task / dirname
                ephemeral.mkdir()
                (ephemeral / "artifact").write_text("temp\n")
                before = self.snapshot_repo()
                result = self.archive_root(f"TASK_ID={TASK}")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(
                    "clean local build/dependency directories (lib, .deps, out, cache, broadcast) before archiving",
                    result.stderr,
                )
                self.assertEqual(self.snapshot_repo(), before)
                shutil.rmtree(ephemeral)

    def test_refuses_preexisting_network_env(self):
        self.finalize_network("local", "EXECUTED")
        self.finalize_network("other", "CANCELED")
        reserved = self.task / "config/local/network.env"
        reserved.write_bytes((self.repo / "config/local.env").read_bytes())
        self.git("add", ".")
        self.git_commit("add reserved network.env")
        before = self.snapshot_repo()
        result = self.archive_root(f"TASK_ID={TASK}")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("network.env is reserved for the archive snapshot", result.stderr)
        self.assertEqual(self.snapshot_repo(), before)

    def test_refuses_uncommitted_changes_and_untracked_files(self):
        self.finalize_network("local", "EXECUTED")
        self.finalize_network("other", "CANCELED")
        # Unstaged finalized edits must be refused so git mv cannot stage stale pre-finalization blobs.
        before = self.snapshot_repo()
        result = self.archive_root(f"TASK_ID={TASK}")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("uncommitted changes", result.stderr)
        self.assertIn("status.json", result.stderr)
        self.assertEqual(self.snapshot_repo(), before)

        # Staged-but-uncommitted edits must also be refused.
        self.git("add", ".")
        result = self.archive_root(f"TASK_ID={TASK}")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("uncommitted changes", result.stderr)
        self.assertEqual(self.snapshot_repo(), before)

        self.git_commit("finalize both")
        # Untracked (non-ignored) execution artifact must be refused.
        untracked = self.task / "records/Example.s.sol/1/run-12345.json"
        untracked.parent.mkdir(parents=True)
        untracked.write_text('{"tx": true}\n')
        before = self.snapshot_repo()
        result = self.archive_root(f"TASK_ID={TASK}")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("uncommitted changes", result.stderr)
        self.assertIn("records/Example.s.sol/1/run-12345.json", result.stderr)
        self.assertEqual(self.snapshot_repo(), before)
        shutil.rmtree(self.task / "records")

        # Unstaged deletion of a tracked file must be refused cleanly before git mv.
        facilitator = self.task / "FACILITATOR.md"
        saved_facilitator = facilitator.read_bytes()
        facilitator.unlink()
        result = self.archive_root(f"TASK_ID={TASK}")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("uncommitted changes", result.stderr)
        self.assertIn("FACILITATOR.md", result.stderr)
        self.assertTrue(self.task.is_dir())
        facilitator.write_bytes(saved_facilitator)

    def test_refuses_dirty_snapshot_sources(self):
        self.finalize_network("local", "EXECUTED")
        self.finalize_network("other", "CANCELED")
        self.git("add", ".")
        self.git_commit("finalize both")

        local_env = self.repo / "config/local.env"
        saved_env = local_env.read_bytes()
        local_env.write_bytes(saved_env + b"L1_RPC_URL=https://private.invalid/secret-key\n")
        before = self.snapshot_repo()
        result = self.archive_root(f"TASK_ID={TASK}")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("uncommitted changes in archive snapshot sources", result.stderr)
        self.assertIn("config/local.env", result.stderr)
        self.assertEqual(self.snapshot_repo(), before)
        self.git("add", "config/local.env")
        result = self.archive_root(f"TASK_ID={TASK}")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("config/local.env", result.stderr)
        self.git("checkout", "HEAD", "--", "config/local.env")

        shared_foundry = self.repo / "active/evm/foundry.toml"
        saved_foundry = shared_foundry.read_bytes()
        shared_foundry.write_bytes(saved_foundry + b"# local tweak\n")
        before = self.snapshot_repo()
        result = self.archive_root(f"TASK_ID={TASK}")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("uncommitted changes in archive snapshot sources", result.stderr)
        self.assertIn("active/evm/foundry.toml", result.stderr)
        self.assertEqual(self.snapshot_repo(), before)

        # When a task owns its own foundry.toml, dirty active/evm/foundry.toml is not a snapshot source.
        (self.task / "foundry.toml").write_text('[profile.default]\nsolc_version = "0.8.20"\n')
        self.git("add", f"active/evm/tasks/{TASK}/foundry.toml")
        self.git_commit("add task-local foundry.toml")
        result = self.archive_root(f"TASK_ID={TASK}")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            (self.repo / "archive/evm" / TASK / "foundry.toml").read_text(),
            '[profile.default]\nsolc_version = "0.8.20"\n',
        )

    def test_refuses_gitignored_local_artifacts_with_clean_hint(self):
        self.finalize_network("local", "EXECUTED")
        self.finalize_network("other", "CANCELED")
        self.git("add", ".")
        self.git_commit("finalize both")
        for rel in (
            "records/Example.s.sol/1/run-latest.json",
            "records/Example.s.sol/1/dry-run/run-latest.json",
            ".DS_Store",
        ):
            with self.subTest(rel=rel):
                ignored = self.task / rel
                ignored.parent.mkdir(parents=True, exist_ok=True)
                ignored.write_text("local\n")
                self.assertEqual(self.git("status", "--porcelain").stdout.strip(), "")
                before = self.snapshot_repo()
                result = self.archive_root(f"TASK_ID={TASK}")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("ignored local files", result.stderr)
                self.assertIn(rel, result.stderr)
                self.assertIn("git clean -ffdX", result.stderr)
                self.assertEqual(self.snapshot_repo(), before)
                ignored.unlink()
                if (self.task / "records").exists():
                    shutil.rmtree(self.task / "records")
        # Ignored directory containing a symlink must report ignored local files before symlink inspection.
        ignored_link = self.task / "signer-tool/node_modules/.bin/tool"
        ignored_link.parent.mkdir(parents=True)
        ignored_link.symlink_to(self.task / "Makefile")
        result = self.archive_root(f"TASK_ID={TASK}")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ignored local files", result.stderr)
        self.assertIn("signer-tool/node_modules/.bin/tool", result.stderr)
        shutil.rmtree(self.task / "signer-tool")
        # Real nested git repo in ignored signer-tool/ (as created by make checkout-signer-tool)
        # must be refused and cleaned by the suggested git clean -ffdX command.
        nested = self.task / "signer-tool"
        nested.mkdir()
        self.assertEqual(run("git", "init", "-qb", "main", cwd=nested).returncode, 0)
        (nested / "package.json").write_text("{}\n")
        self.assertEqual(run("git", "add", ".", cwd=nested).returncode, 0)
        self.assertEqual(
            run(
                "git", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null",
                "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                "commit", "-qm", "nested", cwd=nested,
            ).returncode,
            0,
        )
        result = self.archive_root(f"TASK_ID={TASK}")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ignored local files", result.stderr)
        self.assertIn("signer-tool/", result.stderr)
        self.assertIn("git clean -ffdX", result.stderr)
        self.git("clean", "-ffdX", "--", f"active/evm/tasks/{TASK}")
        self.assertFalse(nested.exists())
        result = self.archive_root(f"TASK_ID={TASK}")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((self.repo / "archive/evm" / TASK).is_dir())

    def test_refuses_non_directory_signatures_artifact(self):
        self.finalize_network("local", "EXECUTED")
        self.finalize_network("other", "CANCELED")
        (self.task / "signatures").write_text("not a dir\n")
        self.git("add", ".")
        self.git_commit("add bad signatures file")
        before = self.snapshot_repo()
        result = self.archive_root(f"TASK_ID={TASK}")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unexpected signatures artifact", result.stderr)
        self.assertEqual(self.snapshot_repo(), before)

    def test_refuses_untracked_task_and_non_git_repo(self):
        untracked_task_id = "2026-10-21-untracked"
        self.scaffold("TASK_SLUG=untracked", "TASK_DATE=2026-10-21", "TASK_NETWORK=local")
        untracked_task = self.repo / "active/evm/tasks" / untracked_task_id
        (untracked_task / "config/local/README.md").write_text(f"# {untracked_task_id}\n\nStatus: CANCELED\n")
        status_path = untracked_task / "status.json"
        data = json.loads(status_path.read_text())
        data["networks"]["local"]["step"] = "canceled"
        status_path.write_text(json.dumps(data, indent=2) + "\n")
        before = self.snapshot_repo()
        result = self.archive_root(f"TASK_ID={untracked_task_id}")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not tracked by git", result.stderr)
        self.assertEqual(self.snapshot_repo(), before)
        shutil.rmtree(untracked_task)

        self.finalize_network("local", "EXECUTED")
        self.finalize_network("other", "CANCELED")
        shutil.rmtree(self.repo / ".git")
        before = self.snapshot_repo()
        result = self.archive_root(f"TASK_ID={TASK}")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("requires a git repository", result.stderr)
        self.assertEqual(self.snapshot_repo(), before)

    def test_archive_snapshots_foundry_and_network_envs(self):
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
        blocked = run("make", "TASK_NETWORK=local", "help", cwd=archived, env=self.env)
        self.assertNotEqual(blocked.returncode, 0)
        self.assertIn("network.env is reserved for the archive snapshot", blocked.stderr)

    def test_archive_preserves_task_local_foundry_toml(self):
        custom_toml = b'[profile.default]\nsolc_version = "0.8.20"\n'
        (self.task / "foundry.toml").write_bytes(custom_toml)
        self.finalize_network("local", "EXECUTED")
        self.finalize_network("other", "CANCELED")
        self.git("add", ".")
        self.git_commit("finalize local foundry task")

        result = self.archive_root(f"TASK_ID={TASK}")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.task.exists())
        archived = self.repo / "archive/evm" / TASK
        self.assertEqual((archived / "foundry.toml").read_bytes(), custom_toml)
        for net in ("local", "other"):
            self.assertTrue((archived / "config" / net / "network.env").is_file())

    def test_rolls_back_git_mv_and_metadata_on_post_move_failure(self):
        self.finalize_network("local", "EXECUTED")
        self.finalize_network("other", "CANCELED")
        self.git("add", ".")
        self.git_commit("finalize task")
        before = self.snapshot_repo()

        real_snapshot = archive._snapshot_files
        calls = 0

        def fail_on_verify(directory):
            nonlocal calls
            calls += 1
            if calls == 2:
                return {}
            return real_snapshot(directory)

        with patch.object(archive, "_snapshot_files", side_effect=fail_on_verify):
            with self.assertRaisesRegex(ValueError, "archive artifact verification failed"):
                archive.archive_active(self.repo, TASK)

        self.assertTrue(self.task.is_dir())
        self.assertFalse((self.repo / "archive/evm" / TASK).exists())
        self.assertEqual(self.snapshot_repo(), before)
        self.assertEqual(self.git("status", "--porcelain").stdout.strip(), "")

    def test_rolls_back_partial_metadata_write_without_leaking_files(self):
        self.finalize_network("local", "EXECUTED")
        self.finalize_network("other", "CANCELED")
        self.git("add", ".")
        self.git_commit("finalize task")
        before = self.snapshot_repo()

        real_write_bytes = Path.write_bytes
        writes = 0

        def fail_second_write(path, data):
            nonlocal writes
            writes += 1
            if writes == 2:
                raise OSError("simulated disk full")
            return real_write_bytes(path, data)

        with patch.object(Path, "write_bytes", autospec=True, side_effect=fail_second_write):
            with self.assertRaisesRegex(OSError, "simulated disk full"):
                archive.archive_active(self.repo, TASK)

        self.assertTrue(self.task.is_dir())
        self.assertFalse((self.task / "foundry.toml").exists())
        self.assertFalse((self.repo / "archive/evm" / TASK).exists())
        self.assertEqual(self.snapshot_repo(), before)
        self.assertEqual(self.git("status", "--porcelain").stdout.strip(), "")

    def test_surfaces_rollback_failure_instead_of_swallowing_it(self):
        self.finalize_network("local", "EXECUTED")
        self.finalize_network("other", "CANCELED")
        self.git("add", ".")
        self.git_commit("finalize task")

        real_snapshot = archive._snapshot_files
        calls = 0

        def fail_on_verify(directory):
            nonlocal calls
            calls += 1
            if calls == 2:
                return {}
            return real_snapshot(directory)

        real_run = subprocess.run
        failed = subprocess.CompletedProcess(["git"], 1, stdout="", stderr="index locked\n")

        def fail_rollback_git(cmd, *args, **kwargs):
            if cmd[:1] == ["git"] and ("rm" in cmd or (len(cmd) > 5 and cmd[3] == "mv" and cmd[5].startswith("archive/"))):
                return failed
            return real_run(cmd, *args, **kwargs)

        with (
            patch.object(archive, "_snapshot_files", side_effect=fail_on_verify),
            patch.object(archive.subprocess, "run", side_effect=fail_rollback_git),
        ):
            with self.assertRaisesRegex(ValueError, "rollback failed.*index locked"):
                archive.archive_active(self.repo, TASK)

    def test_rollback_skips_reverse_move_when_metadata_cleanup_fails(self):
        self.finalize_network("local", "EXECUTED")
        self.finalize_network("other", "CANCELED")
        self.git("add", ".")
        self.git_commit("finalize task")

        real_write_bytes = Path.write_bytes
        writes = 0

        def fail_second_write(path, data):
            nonlocal writes
            writes += 1
            if writes == 2:
                raise OSError("simulated disk full")
            return real_write_bytes(path, data)

        real_unlink = Path.unlink

        def fail_unlink(path, *args, **kwargs):
            if path.name == "foundry.toml":
                raise PermissionError("cannot unlink foundry.toml")
            return real_unlink(path, *args, **kwargs)

        with (
            patch.object(Path, "write_bytes", autospec=True, side_effect=fail_second_write),
            patch.object(Path, "unlink", autospec=True, side_effect=fail_unlink),
        ):
            with self.assertRaisesRegex(ValueError, "rollback failed.*cannot unlink foundry.toml"):
                archive.archive_active(self.repo, TASK)

        # Must not move unremoved metadata back into active/evm/tasks/.
        self.assertFalse(self.task.exists())
        self.assertTrue((self.repo / "archive/evm" / TASK / "foundry.toml").exists())


class TaskMakefileGuards(ActiveLifecycleFixture):
    def make_task(self, target=None, network="local", *extra, env=None):
        args = ["make"]
        if network is not None:
            args.append(f"TASK_NETWORK={network}")
        if target:
            args.append(target)
        args.extend(extra)
        return run(*args, cwd=self.task, env=env if env is not None else self.env)

    def test_scaffold_includes_shared_task_mk(self):
        self.assertIn("scripts/Task.mk", (self.task / "Makefile").read_text())

    def test_requires_command_line_task_network(self):
        env_with_network = {**self.env, "TASK_NETWORK": "local"}
        for target in ("help", "forge-deps"):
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

    def test_resolves_shared_project_dir_and_variables_even_with_local_foundry_toml(self):
        probe = self.repo / "probe.mk"
        probe.write_text(
            ".PHONY: print-vars\n"
            "print-vars:\n"
            "\t@printf 'PROJECT_DIR=%s\\nTASK_DIR=%s\\nRPC_URL=%s\\nVALIDATIONS_DIR=%s\\nTASK_ORIGIN_DIR=%s\\nSIGNATURE_DIR=%s\\n' "
            "'$(PROJECT_DIR)' '$(TASK_DIR)' '$(RPC_URL)' '$(VALIDATIONS_DIR)' '$(TASK_ORIGIN_DIR)' '$(SIGNATURE_DIR)'\n"
        )
        result = self.make_task("print-vars", "local", "-f", "Makefile", "-f", str(probe))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        values = dict(line.split("=", 1) for line in result.stdout.strip().splitlines())
        self.assertEqual(Path(values["PROJECT_DIR"]).resolve(), (self.repo / "active/evm").resolve())
        self.assertEqual(values["TASK_DIR"], f"tasks/{TASK}")
        self.assertEqual(values["RPC_URL"], "http://127.0.0.1:1")
        self.assertEqual(Path(values["VALIDATIONS_DIR"]).resolve(), (self.task / "config/local/validations").resolve())
        self.assertEqual(Path(values["TASK_ORIGIN_DIR"]).resolve(), (self.task / "config/local").resolve())
        self.assertEqual(Path(values["SIGNATURE_DIR"]).resolve(), (self.task / "signatures/local").resolve())

        (self.task / "foundry.toml").write_text("[profile.default]\n")
        local_result = self.make_task("print-vars", "local", "-f", "Makefile", "-f", str(probe))
        self.assertEqual(local_result.returncode, 0, local_result.stdout + local_result.stderr)
        local_values = dict(line.split("=", 1) for line in local_result.stdout.strip().splitlines())
        self.assertEqual(Path(local_values["PROJECT_DIR"]).resolve(), (self.repo / "active/evm").resolve())
        self.assertEqual(local_values["TASK_DIR"], f"tasks/{TASK}")

    def test_exported_rpc_url_does_not_override_l1_rpc_url(self):
        probe = self.repo / "probe-rpc.mk"
        probe.write_text(".PHONY: print-rpc\nprint-rpc:\n\t@printf '%s\\n' '$(RPC_URL)'\n")
        env_with_rpc = {**self.env, "RPC_URL": "http://ambient.invalid:9999"}
        result = self.make_task("print-rpc", "local", "-f", "Makefile", "-f", str(probe), env=env_with_rpc)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.strip(), "http://127.0.0.1:1")

    def test_default_goal_and_command_line_overrides(self):
        bare = self.make_task(None, "local")
        self.assertEqual(bare.returncode, 0, bare.stdout + bare.stderr)
        self.assertIn("Implement the task scripts and targets", bare.stdout)

        probe = self.repo / "probe-overrides.mk"
        probe.write_text(
            ".PHONY: print-overrides\n"
            "print-overrides:\n"
            "\t@printf 'PROJECT_DIR=%s\\nVALIDATIONS_DIR=%s\\n' '$(PROJECT_DIR)' '$(VALIDATIONS_DIR)'\n"
        )
        override_project = self.repo / "custom-project"
        override_validations = self.repo / "custom-validations"
        result = self.make_task(
            "print-overrides",
            "local",
            "-f", "Makefile", "-f", str(probe),
            f"PROJECT_DIR={override_project}",
            f"VALIDATIONS_DIR={override_validations}",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        values = dict(line.split("=", 1) for line in result.stdout.strip().splitlines())
        self.assertEqual(Path(values["PROJECT_DIR"]), override_project)
        self.assertEqual(Path(values["VALIDATIONS_DIR"]), override_validations)

    def test_archive_task_refused_even_with_standby_task_dir_override(self):
        env_hijack = self.make_task(
            "archive-task", "local", f"TASK_ID={TASK}", env={**self.env, "STANDBY_TASK_DIR": "/tmp/hijack"},
        )
        self.assertNotEqual(env_hijack.returncode, 0)
        self.assertIn("run from the repository root", env_hijack.stdout + env_hijack.stderr)
        cli_hijack = self.make_task("archive-task", "local", f"TASK_ID={TASK}", "STANDBY_TASK_DIR=/tmp/hijack")
        self.assertNotEqual(cli_hijack.returncode, 0)
        self.assertIn("run from the repository root", cli_hijack.stdout + cli_hijack.stderr)


if __name__ == "__main__":
    unittest.main()
