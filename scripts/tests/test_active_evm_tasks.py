import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/check-active-evm-tasks.py"

SPEC = importlib.util.spec_from_file_location("check_active_evm_tasks", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)

COMMIT_A = "385f21a41f277d287db92fffe88dca41299162ea"
COMMIT_B = "8c21f6d08a36b4059ae2bb8938f1e7e758a0e962"


def make_fake_forge(directory, log_path):
    forge = directory / "forge"
    forge.write_text(
        f"""#!{sys.executable}
import json, os, sys
from pathlib import Path

log_path = Path({str(log_path)!r})
entry = {{"cwd": os.getcwd(), "args": sys.argv[1:]}}
with log_path.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(entry) + "\\n")
if sys.argv[1:2] == ["install"]:
    (Path.cwd() / "lib/contracts").mkdir(parents=True, exist_ok=True)
if os.environ.get("FAKE_FORGE_FAIL") == sys.argv[1]:
    sys.exit(1)
""",
        encoding="utf-8",
    )
    forge.chmod(forge.stat().st_mode | stat.S_IXUSR)
    return forge


class ActiveEvmTasksTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.repo = self.base / "repo"
        (self.repo / "active/evm/tasks").mkdir(parents=True)
        (self.repo / "active/evm/script").mkdir(parents=True)
        (self.repo / "active/evm/foundry.toml").write_text("[profile.default]\n", encoding="utf-8")
        (self.repo / "Makefile").write_text(
            "forge-deps:\n"
            "\tcd $(PROJECT_DIR) && $(MISE_EXEC) forge install --no-git github.com/base/contracts@$(BASE_CONTRACTS_COMMIT)\n",
            encoding="utf-8",
        )
        self.log = self.base / "forge.log"
        self.forge = make_fake_forge(self.base, self.log)

    def put(self, relpath, content=""):
        path = self.repo / relpath
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def run_cli(self, *args, env=None):
        run_env = os.environ.copy()
        run_env.pop("BASE_CONTRACTS_COMMIT", None)
        if env:
            run_env.update(env)
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), *args, "--repo", str(self.repo), "--forge", str(self.forge)],
            capture_output=True,
            text=True,
            env=run_env,
        )

    def forge_calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def test_zero_files_passes_fmt_and_build(self):
        self.put("active/evm/tasks/2026-10-01-common-only/config/zeronet/.env", "")
        fmt = self.run_cli("fmt")
        self.assertEqual(fmt.returncode, 0, fmt.stderr)
        self.assertIn("No active EVM task Solidity scripts", fmt.stdout)

        build = self.run_cli("build")
        self.assertEqual(build.returncode, 0, build.stderr)
        self.assertIn("No active EVM task Solidity scripts", build.stdout)
        self.assertEqual(self.forge_calls(), [])

    def test_parse_contracts_commit_handles_quotes_exports_and_comments(self):
        env_file = self.put(
            "active/evm/tasks/t/config/zeronet/.env",
            f"# comment\nexport BASE_CONTRACTS_COMMIT=\"{COMMIT_A}\" # inline\n",
        )
        self.assertEqual(MODULE.parse_contracts_commit(env_file), COMMIT_A)

        env_empty = self.put("active/evm/tasks/t/config/sepolia/.env", "BASE_CONTRACTS_COMMIT=\n")
        self.assertIsNone(MODULE.parse_contracts_commit(env_empty))

    def test_groups_by_commit_including_multi_network_and_fallback(self):
        self.put("active/evm/tasks/task-a/script/A.s.sol", "// A\n")
        self.put("active/evm/tasks/task-a/config/zeronet/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\n")
        self.put("active/evm/tasks/task-a/config/sepolia/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\n")

        self.put("active/evm/tasks/task-b/script/B1.s.sol", "// B1\n")
        self.put("active/evm/tasks/task-b/script/sub/B2.s.sol", "// B2\n")
        self.put("active/evm/tasks/task-b/config/zeronet/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_B}\n")
        self.put("active/evm/tasks/task-b/config/sepolia/.env", "BASE_CONTRACTS_COMMIT=\n")

        self.put("active/evm/tasks/task-c/script/C.s.sol", "// C\n")

        groups = MODULE.group_scripts_by_commit(self.repo, default_commit=COMMIT_A)
        self.assertEqual(
            groups,
            {
                COMMIT_A: [
                    "tasks/task-a/script/A.s.sol",
                    "tasks/task-b/script/B1.s.sol",
                    "tasks/task-b/script/sub/B2.s.sol",
                    "tasks/task-c/script/C.s.sol",
                ],
                COMMIT_B: [
                    "tasks/task-b/script/B1.s.sol",
                    "tasks/task-b/script/sub/B2.s.sol",
                ],
            },
        )

    def test_unset_commit_without_default_errors(self):
        self.put("active/evm/tasks/task-a/script/A.s.sol", "// A\n")
        self.put("active/evm/tasks/task-a/config/zeronet/.env", "BASE_CONTRACTS_COMMIT=\n")
        with self.assertRaisesRegex(ValueError, "BASE_CONTRACTS_COMMIT is unset"):
            MODULE.group_scripts_by_commit(self.repo, default_commit="")

    def test_invalid_commit_rejected(self):
        self.put("active/evm/tasks/task-a/script/A.s.sol", "// A\n")
        self.put("active/evm/tasks/task-a/config/zeronet/.env", "BASE_CONTRACTS_COMMIT=$(rm -rf /)\n")
        with self.assertRaisesRegex(ValueError, "invalid BASE_CONTRACTS_COMMIT"):
            MODULE.group_scripts_by_commit(self.repo, default_commit=COMMIT_A)

    def test_fmt_runs_on_all_active_task_scripts(self):
        self.put("active/evm/tasks/task-a/script/A.s.sol", "// A\n")
        self.put("active/evm/tasks/task-b/script/B.s.sol", "// B\n")
        res = self.run_cli("fmt")
        self.assertEqual(res.returncode, 0, res.stderr)
        calls = self.forge_calls()
        self.assertEqual(len(calls), 1)
        self.assertEqual(Path(calls[0]["cwd"]).resolve(), (self.repo / "active/evm").resolve())
        self.assertEqual(
            calls[0]["args"],
            ["fmt", "--check", "tasks/task-a/script/A.s.sol", "tasks/task-b/script/B.s.sol"],
        )

    def test_build_reuses_installed_commit_and_installs_each_other_pin_once(self):
        (self.repo / "active/evm/lib/contracts").mkdir(parents=True)
        self.put("active/evm/tasks/task-a/script/A.s.sol", "// A\n")
        self.put("active/evm/tasks/task-a/config/zeronet/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\n")
        self.put("active/evm/tasks/task-b/script/B.s.sol", "// B\n")
        self.put("active/evm/tasks/task-b/config/zeronet/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_B}\n")
        self.put("active/evm/tasks/task-c/script/C.s.sol", "// C\n")
        self.put("active/evm/tasks/task-c/config/sepolia/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_B}\n")

        res = self.run_cli("build", "--default-commit", COMMIT_A, "--installed-commit", COMMIT_A)
        self.assertEqual(res.returncode, 0, res.stderr)

        calls = self.forge_calls()
        # 1) direct forge build in active/evm for COMMIT_A
        # 2) single forge install in temp dir for COMMIT_B
        # 3) single forge build in temp dir for both task-b and task-c
        self.assertEqual(len(calls), 3)
        self.assertEqual(Path(calls[0]["cwd"]).resolve(), (self.repo / "active/evm").resolve())
        self.assertEqual(calls[0]["args"], ["build", "tasks/task-a/script/A.s.sol"])

        self.assertNotEqual(Path(calls[1]["cwd"]).resolve(), (self.repo / "active/evm").resolve())
        self.assertEqual(calls[1]["args"], ["install", "--no-git", f"github.com/base/contracts@{COMMIT_B}"])

        self.assertEqual(calls[2]["cwd"], calls[1]["cwd"])
        self.assertEqual(
            calls[2]["args"],
            ["build", "tasks/task-b/script/B.s.sol", "tasks/task-c/script/C.s.sol"],
        )

    def test_build_propagates_forge_failure(self):
        (self.repo / "active/evm/lib/contracts").mkdir(parents=True)
        self.put("active/evm/tasks/task-a/script/A.s.sol", "// A\n")
        self.put("active/evm/tasks/task-a/config/zeronet/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\n")
        res = self.run_cli(
            "build",
            "--default-commit",
            COMMIT_A,
            "--installed-commit",
            COMMIT_A,
            env={"FAKE_FORGE_FAIL": "build"},
        )
        self.assertEqual(res.returncode, 1)
        self.assertIn("compilation failed", res.stderr)


if __name__ == "__main__":
    unittest.main()
