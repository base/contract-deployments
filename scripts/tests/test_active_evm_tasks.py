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
cwd = Path.cwd()
entry = {{
    "cwd": str(cwd),
    "args": sys.argv[1:],
    "has_foundry_toml": (cwd / "foundry.toml").is_file(),
    "foundry_toml": (cwd / "foundry.toml").read_text(encoding="utf-8") if (cwd / "foundry.toml").is_file() else None,
    "has_lib_contracts": (cwd / "lib/contracts").is_dir(),
    "has_parent_lib_contracts": (cwd.parent.parent / "lib/contracts").is_dir(),
    "has_tasks": (cwd / "tasks").exists(),
    "has_script": (cwd / "script").exists(),
}}
with log_path.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(entry) + "\\n")
if sys.argv[1:2] == ["install"]:
    (cwd / "lib/contracts").mkdir(parents=True, exist_ok=True)
    for arg in sys.argv[2:]:
        if "@" in arg and not arg.startswith("-"):
            name = arg.rsplit("/", 1)[-1].split("@", 1)[0]
            (cwd / "lib" / name).mkdir(parents=True, exist_ok=True)
if sys.argv[1:2] == ["build"]:
    (cwd / "out").mkdir(exist_ok=True)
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
            ".PHONY: deps bootstrap-mise install-eip712sign clean-lib forge-deps\n"
            "deps: bootstrap-mise install-eip712sign clean-lib forge-deps\n"
            "bootstrap-mise:\n"
            "\t@echo 'UNEXPECTED bootstrap-mise' >&2; exit 99\n"
            "install-eip712sign:\n"
            "\t@echo 'UNEXPECTED install-eip712sign' >&2; exit 99\n"
            "clean-lib:\n"
            "\t@echo 'UNEXPECTED clean-lib' >&2; exit 99\n"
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

    def test_parse_contracts_commit_edge_cases_and_make_operators(self):
        cases = [
            (f"BASE_CONTRACTS_COMMIT='{COMMIT_A}' # inline\n", COMMIT_A),
            (f"BASE_CONTRACTS_COMMIT={COMMIT_A} # unquoted comment\n", COMMIT_A),
            (f"BASE_CONTRACTS_COMMIT := {COMMIT_A}\n", COMMIT_A),
            (f"BASE_CONTRACTS_COMMIT ?= {COMMIT_B}\n", COMMIT_B),
            (f"export BASE_CONTRACTS_COMMIT := '{COMMIT_B}'\n", COMMIT_B),
            ("BASE_CONTRACTS_COMMIT=\"\" # empty quoted\n", None),
        ]
        for idx, (content, expected) in enumerate(cases):
            env_file = self.put(f"active/evm/tasks/t/config/net{idx}/.env", content)
            self.assertEqual(MODULE.parse_contracts_commit(env_file), expected, content)

        unterminated_double = self.put("active/evm/tasks/t/config/bad1/.env", f'BASE_CONTRACTS_COMMIT="{COMMIT_A}\n')
        with self.assertRaisesRegex(ValueError, "unterminated quote"):
            MODULE.parse_contracts_commit(unterminated_double)

        unterminated_single = self.put("active/evm/tasks/t/config/bad2/.env", f"BASE_CONTRACTS_COMMIT='{COMMIT_A}\n")
        with self.assertRaisesRegex(ValueError, "unterminated quote"):
            MODULE.parse_contracts_commit(unterminated_single)

        trailing_text = self.put(
            "active/evm/tasks/t/config/bad3/.env", f'BASE_CONTRACTS_COMMIT="{COMMIT_A}" extra\n'
        )
        with self.assertRaisesRegex(ValueError, "unexpected trailing text"):
            MODULE.parse_contracts_commit(trailing_text)

        makefile = self.put(
            "active/evm/tasks/t/Makefile",
            f"target:\n\tBASE_CONTRACTS_COMMIT={COMMIT_B} echo hi\n",
        )
        self.assertIsNone(MODULE.parse_contracts_commit(makefile, top_level_only=True))

    def test_makefile_commit_fallback_precedence(self):
        # No config/*/.env -> Makefile pin used instead of default_commit.
        task_mk_only = self.repo / "active/evm/tasks/task-mk-only"
        self.put("active/evm/tasks/task-mk-only/script/A.s.sol", "// A\n")
        self.put("active/evm/tasks/task-mk-only/Makefile", f"BASE_CONTRACTS_COMMIT := {COMMIT_B}\n")
        self.assertEqual(MODULE.resolve_task_commits(task_mk_only, default=COMMIT_A), [(COMMIT_B, [])])

        # config/*/.env exists without commit -> Makefile ?= pin used before default_commit.
        task_env_empty = self.repo / "active/evm/tasks/task-env-empty"
        self.put("active/evm/tasks/task-env-empty/script/B.s.sol", "// B\n")
        self.put("active/evm/tasks/task-env-empty/config/zeronet/.env", "OTHER=1\n")
        self.put("active/evm/tasks/task-env-empty/Makefile", f"BASE_CONTRACTS_COMMIT ?= {COMMIT_B}\n")
        self.assertEqual(
            MODULE.resolve_task_commits(task_env_empty, default=COMMIT_A),
            [(COMMIT_B, ["zeronet"])],
        )

        # config/*/.env pin overrides Makefile pin.
        task_env_wins = self.repo / "active/evm/tasks/task-env-wins"
        self.put("active/evm/tasks/task-env-wins/script/C.s.sol", "// C\n")
        self.put("active/evm/tasks/task-env-wins/config/zeronet/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\n")
        self.put("active/evm/tasks/task-env-wins/Makefile", f"BASE_CONTRACTS_COMMIT ?= {COMMIT_B}\n")
        self.assertEqual(
            MODULE.resolve_task_commits(task_env_wins, default=COMMIT_A),
            [(COMMIT_A, ["zeronet"])],
        )

    def test_resolve_task_commits_returns_all_networks_and_fallbacks(self):
        task_a = self.repo / "active/evm/tasks/task-a"
        self.put("active/evm/tasks/task-a/script/A.s.sol", "// A\n")
        self.put("active/evm/tasks/task-a/config/zeronet/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\n")
        self.put("active/evm/tasks/task-a/config/sepolia/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\n")
        self.assertEqual(
            MODULE.resolve_task_commits(task_a, default=COMMIT_B),
            [(COMMIT_A, ["sepolia", "zeronet"])],
        )

        task_b = self.repo / "active/evm/tasks/task-b"
        self.put("active/evm/tasks/task-b/script/B1.s.sol", "// B1\n")
        self.put("active/evm/tasks/task-b/config/zeronet/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_B}\n")
        self.put("active/evm/tasks/task-b/config/sepolia/.env", "BASE_CONTRACTS_COMMIT=\n")
        self.assertEqual(
            MODULE.resolve_task_commits(task_b, default=COMMIT_A),
            [(COMMIT_A, ["sepolia"]), (COMMIT_B, ["zeronet"])],
        )

        task_c = self.repo / "active/evm/tasks/task-c"
        self.put("active/evm/tasks/task-c/script/C.s.sol", "// C\n")
        self.assertEqual(
            MODULE.resolve_task_commits(task_c, default=COMMIT_A),
            [(COMMIT_A, [])],
        )

    def test_unset_commit_without_default_errors(self):
        task_a = self.repo / "active/evm/tasks/task-a"
        self.put("active/evm/tasks/task-a/script/A.s.sol", "// A\n")
        self.put("active/evm/tasks/task-a/config/zeronet/.env", "BASE_CONTRACTS_COMMIT=\n")
        with self.assertRaisesRegex(ValueError, "BASE_CONTRACTS_COMMIT is unset"):
            MODULE.resolve_task_commits(task_a, default="")

    def test_invalid_commit_rejected(self):
        task_a = self.repo / "active/evm/tasks/task-a"
        self.put("active/evm/tasks/task-a/script/A.s.sol", "// A\n")
        self.put("active/evm/tasks/task-a/config/zeronet/.env", "BASE_CONTRACTS_COMMIT=$(rm -rf /)\n")
        with self.assertRaisesRegex(ValueError, "invalid BASE_CONTRACTS_COMMIT"):
            MODULE.resolve_task_commits(task_a, default=COMMIT_A)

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

    def test_fmt_covers_both_script_and_test_directories(self):
        self.put("active/evm/tasks/task-a/script/A.s.sol", "// A\n")
        self.put("active/evm/tasks/task-a/test/A.t.sol", "// A test\n")
        self.put("active/evm/tasks/task-b/test/sub/B.t.sol", "// B test\n")
        res = self.run_cli("fmt")
        self.assertEqual(res.returncode, 0, res.stderr)
        calls = self.forge_calls()
        self.assertEqual(len(calls), 1)
        self.assertEqual(
            calls[0]["args"],
            [
                "fmt",
                "--check",
                "tasks/task-a/script/A.s.sol",
                "tasks/task-a/test/A.t.sol",
                "tasks/task-b/test/sub/B.t.sol",
            ],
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
        # Verify temp-dir layout during build and automatic cleanup afterward.
        self.assertTrue(calls[2]["has_foundry_toml"])
        self.assertTrue(calls[2]["has_lib_contracts"])
        self.assertTrue(calls[2]["has_tasks"])
        self.assertTrue(calls[2]["has_script"])
        self.assertFalse(Path(calls[2]["cwd"]).exists())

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

    def test_standard_task_with_root_makefile_reuses_installed_commit(self):
        (self.repo / "active/evm/lib/contracts").mkdir(parents=True)
        self.put("active/evm/tasks/task-std/script/Std.s.sol", "// std\n")
        self.put("active/evm/tasks/task-std/config/sepolia/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\n")
        self.put("active/evm/tasks/task-std/config/zeronet/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\n")
        self.put(
            "active/evm/tasks/task-std/Makefile",
            "include ../../../../Makefile\n"
            "ifneq ($(origin TASK_NETWORK),command line)\n"
            "$(error TASK_NETWORK is required on command line)\n"
            "endif\n"
            "include config/$(TASK_NETWORK)/.env\n",
        )

        res = self.run_cli("build", "--default-commit", COMMIT_A, "--installed-commit", COMMIT_A)
        self.assertEqual(res.returncode, 0, res.stderr)
        calls = self.forge_calls()
        self.assertEqual(len(calls), 1)
        self.assertEqual(Path(calls[0]["cwd"]).resolve(), (self.repo / "active/evm").resolve())
        self.assertEqual(calls[0]["args"], ["build", "tasks/task-std/script/Std.s.sol"])

    def test_standard_task_ignores_inherited_makeflags_during_probe(self):
        (self.repo / "active/evm/lib/contracts").mkdir(parents=True)
        self.put("active/evm/tasks/task-std/script/Std.s.sol", "// std\n")
        self.put("active/evm/tasks/task-std/config/zeronet/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\n")
        self.put(
            "active/evm/tasks/task-std/Makefile",
            "include ../../../../Makefile\n"
            "ifneq ($(origin TASK_NETWORK),command line)\n"
            "$(error TASK_NETWORK is required on command line)\n"
            "endif\n"
            "include config/$(TASK_NETWORK)/.env\n",
        )

        res = self.run_cli(
            "build",
            "--default-commit",
            COMMIT_A,
            "--installed-commit",
            COMMIT_A,
            env={"MAKEFLAGS": "-w", "MAKELEVEL": "1"},
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        calls = self.forge_calls()
        self.assertEqual(len(calls), 1)
        self.assertEqual(Path(calls[0]["cwd"]).resolve(), (self.repo / "active/evm").resolve())
        self.assertEqual(calls[0]["args"], ["build", "tasks/task-std/script/Std.s.sol"])
        self.assertNotIn("in isolated workspace", res.stdout)

    def test_isolated_task_extra_deps_and_apply_patches(self):
        (self.repo / "active/evm/lib/contracts").mkdir(parents=True)
        trace_file = self.base / "make-trace.log"
        self.put("active/evm/tasks/task-std/script/Std.s.sol", "// std\n")
        self.put("active/evm/tasks/task-std/config/zeronet/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\n")

        self.put("active/evm/tasks/task-iso/script/Iso.s.sol", "// iso\n")
        self.put("active/evm/tasks/task-iso/config/sepolia/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\n")
        self.put(
            "active/evm/tasks/task-iso/Makefile",
            "include ../../../../Makefile\n"
            "ifneq ($(origin TASK_NETWORK),command line)\n"
            "$(error TASK_NETWORK is required on command line)\n"
            "endif\n"
            "PROJECT_DIR := $(abspath ../..)\n"
            ".PHONY: deps task-extra-deps apply-patches\n"
            "deps: task-extra-deps apply-patches\n"
            "task-extra-deps:\n"
            f"\t@echo \"extra:$(PROJECT_DIR):$(TASK_NETWORK):$(MISE_EXEC)\" >> {trace_file}\n"
            "\tcd $(PROJECT_DIR) && $(MISE_EXEC) forge install --no-git github.com/OpenZeppelin/openzeppelin-contracts@abc123\n"
            "apply-patches:\n"
            f"\t@echo \"patch:$(PROJECT_DIR):$(TASK_NETWORK):$(MISE_EXEC)\" >> {trace_file}\n"
            "\ttest -d $(PROJECT_DIR)/lib/contracts && touch $(PROJECT_DIR)/lib/contracts/.patched\n",
        )

        res = self.run_cli("build", "--default-commit", COMMIT_A, "--installed-commit", COMMIT_A)
        self.assertEqual(res.returncode, 0, res.stderr)

        calls = self.forge_calls()
        # 0: standard task reuses active/evm
        # 1: isolated task runs forge-deps in temp workspace
        # 2: isolated task runs stubbed make deps (task-extra-deps + apply-patches) in same temp workspace
        # 3: isolated task runs forge build in same temp workspace
        self.assertEqual(len(calls), 4)
        self.assertEqual(Path(calls[0]["cwd"]).resolve(), (self.repo / "active/evm").resolve())
        self.assertEqual(calls[0]["args"], ["build", "tasks/task-std/script/Std.s.sol"])

        iso_tmp = calls[1]["cwd"]
        self.assertNotEqual(Path(iso_tmp).resolve(), (self.repo / "active/evm").resolve())
        self.assertEqual(calls[1]["args"], ["install", "--no-git", f"github.com/base/contracts@{COMMIT_A}"])
        self.assertEqual(calls[2]["cwd"], iso_tmp)
        self.assertEqual(calls[2]["args"], ["install", "--no-git", "github.com/OpenZeppelin/openzeppelin-contracts@abc123"])
        self.assertEqual(calls[3]["cwd"], iso_tmp)
        self.assertEqual(calls[3]["args"], ["build", "tasks/task-iso/script/Iso.s.sol"])
        self.assertFalse(Path(iso_tmp).exists())
        self.assertFalse((self.repo / "active/evm/tasks/task-iso/out").exists())

        trace = trace_file.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(trace), 2)
        self.assertTrue(trace[0].startswith("extra:"))
        self.assertTrue(trace[0].endswith(":sepolia:"))
        self.assertTrue(trace[1].startswith("patch:"))
        self.assertTrue(trace[1].endswith(":sepolia:"))

    def test_isolated_task_conditional_direct_deps_on_later_network(self):
        trace_file = self.base / "conditional-direct.log"
        self.put("active/evm/tasks/task-cond/script/Upgrade.s.sol", "// upgrade\n")
        self.put("active/evm/tasks/task-cond/config/alpha/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\n")
        self.put(
            "active/evm/tasks/task-cond/config/zeta/.env",
            f"BASE_CONTRACTS_COMMIT={COMMIT_A}\nUPGRADE_SCRIPT_NAME=ExecuteWithAllL2Predeploys\n",
        )
        self.put(
            "active/evm/tasks/task-cond/Makefile",
            "include ../../../../Makefile\n"
            "ifneq ($(origin TASK_NETWORK),command line)\n"
            "$(error TASK_NETWORK is required on command line)\n"
            "endif\n"
            "PROJECT_DIR := $(abspath ../..)\n"
            "include config/$(TASK_NETWORK)/.env\n"
            "ifeq ($(UPGRADE_SCRIPT_NAME),ExecuteWithAllL2Predeploys)\n"
            "clean-lib: bootstrap-mise install-eip712sign\n"
            "forge-deps: clean-lib\n"
            "deps:\n"
            f"\t@echo \"direct:$(TASK_NETWORK)\" >> {trace_file}\n"
            "\tcd $(PROJECT_DIR) && $(MISE_EXEC) forge install --no-git github.com/OpenZeppelin/openzeppelin-contracts@abc123\n"
            "endif\n",
        )

        res = self.run_cli("build", "--default-commit", COMMIT_A)
        self.assertEqual(res.returncode, 0, res.stderr)

        calls = self.forge_calls()
        # Only zeta's non-empty deps plan runs (not alpha's empty plan): forge-deps, OZ install, forge build.
        self.assertEqual(len(calls), 3)
        iso_tmp = calls[0]["cwd"]
        self.assertEqual(calls[0]["args"], ["install", "--no-git", f"github.com/base/contracts@{COMMIT_A}"])
        self.assertEqual(calls[1]["cwd"], iso_tmp)
        self.assertEqual(calls[1]["args"], ["install", "--no-git", "github.com/OpenZeppelin/openzeppelin-contracts@abc123"])
        self.assertEqual(calls[2]["cwd"], iso_tmp)
        self.assertEqual(calls[2]["args"], ["build", "tasks/task-cond/script/Upgrade.s.sol"])
        self.assertEqual(trace_file.read_text(encoding="utf-8").splitlines(), ["direct:zeta"])

    def test_isolated_task_deduplicates_distinct_conditional_deps_plans(self):
        trace_file = self.base / "dedup-plans.log"
        self.put("active/evm/tasks/task-cobalt/script/Cobalt.s.sol", "// cobalt\n")
        self.put(
            "active/evm/tasks/task-cobalt/config/mainnet/.env",
            f"BASE_CONTRACTS_COMMIT={COMMIT_A}\nAPPLY_MAX_GAS_LIMIT_PATCH=false\n",
        )
        self.put("active/evm/tasks/task-cobalt/config/sepolia/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\n")
        self.put("active/evm/tasks/task-cobalt/config/zeronet/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\n")
        self.put(
            "active/evm/tasks/task-cobalt/Makefile",
            "include ../../../../Makefile\n"
            "ifndef TASK_NETWORK\n"
            "$(error TASK_NETWORK is required)\n"
            "endif\n"
            "PROJECT_DIR := $(abspath ../..)\n"
            "include config/$(TASK_NETWORK)/.env\n"
            ".PHONY: deps task-extra-deps apply-patches\n"
            "deps: task-extra-deps\n"
            "ifneq ($(APPLY_MAX_GAS_LIMIT_PATCH),false)\n"
            "deps: apply-patches\n"
            "endif\n"
            "task-extra-deps:\n"
            f"\t@echo \"extra\" >> {trace_file}\n"
            "\tcd $(PROJECT_DIR) && $(MISE_EXEC) forge install --no-git github.com/OpenZeppelin/openzeppelin-contracts@abc123\n"
            "apply-patches:\n"
            f"\t@echo \"patch\" >> {trace_file}\n"
            "\ttest -d $(PROJECT_DIR)/lib/contracts && touch $(PROJECT_DIR)/lib/contracts/.patched\n",
        )

        res = self.run_cli("build", "--default-commit", COMMIT_A)
        self.assertEqual(res.returncode, 0, res.stderr)

        calls = self.forge_calls()
        # Distinct plans: mainnet (extra only) + sepolia (extra + patch); zeronet deduplicates with sepolia.
        self.assertEqual(len(calls), 6)
        self.assertEqual(calls[0]["args"], ["install", "--no-git", f"github.com/base/contracts@{COMMIT_A}"])
        self.assertEqual(calls[1]["args"], ["install", "--no-git", "github.com/OpenZeppelin/openzeppelin-contracts@abc123"])
        self.assertEqual(calls[2]["args"], ["build", "tasks/task-cobalt/script/Cobalt.s.sol"])
        self.assertEqual(calls[3]["args"], ["install", "--no-git", f"github.com/base/contracts@{COMMIT_A}"])
        self.assertEqual(calls[4]["args"], ["install", "--no-git", "github.com/OpenZeppelin/openzeppelin-contracts@abc123"])
        self.assertEqual(calls[5]["args"], ["build", "tasks/task-cobalt/script/Cobalt.s.sol"])
        self.assertNotEqual(calls[0]["cwd"], calls[3]["cwd"])
        self.assertEqual(trace_file.read_text(encoding="utf-8").splitlines(), ["extra", "extra", "patch"])
        self.assertIn("(mainnet)", res.stdout)
        self.assertIn("(sepolia)", res.stdout)
        self.assertNotIn("(zeronet)", res.stdout)

    def test_isolated_task_local_foundry_toml(self):
        (self.repo / "active/evm/lib/contracts").mkdir(parents=True)
        local_toml = '[profile.default]\nsrc = "script"\nlibs = ["../../lib"]\n'
        self.put("active/evm/tasks/task-local/foundry.toml", local_toml)
        self.put("active/evm/tasks/task-local/script/Deploy.s.sol", "// deploy\n")
        self.put("active/evm/tasks/task-local/config/sepolia/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\n")

        res = self.run_cli("build", "--default-commit", COMMIT_A, "--installed-commit", COMMIT_A)
        self.assertEqual(res.returncode, 0, res.stderr)

        calls = self.forge_calls()
        self.assertEqual(len(calls), 2)
        tmp_root = Path(calls[0]["cwd"])
        self.assertEqual(calls[0]["args"], ["install", "--no-git", f"github.com/base/contracts@{COMMIT_A}"])

        build_cwd = Path(calls[1]["cwd"])
        self.assertEqual(build_cwd, tmp_root / "tasks/task-local")
        self.assertEqual(calls[1]["args"], ["build", "script/Deploy.s.sol"])
        self.assertEqual(calls[1]["foundry_toml"], local_toml)
        self.assertTrue(calls[1]["has_lib_contracts"])
        self.assertTrue(calls[1]["has_parent_lib_contracts"])
        self.assertTrue(calls[1]["has_script"])
        self.assertFalse(tmp_root.exists())
        self.assertFalse((self.repo / "active/evm/tasks/task-local/out").exists())

    def test_isolated_task_extra_deps_failure_propagates(self):
        self.put("active/evm/tasks/task-fail/script/Fail.s.sol", "// fail\n")
        self.put("active/evm/tasks/task-fail/config/zeronet/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\n")
        self.put(
            "active/evm/tasks/task-fail/Makefile",
            "deps: task-extra-deps\ntask-extra-deps:\n\texit 2\n",
        )
        res = self.run_cli("build", "--default-commit", COMMIT_A)
        self.assertEqual(res.returncode, 2)
        self.assertIn("Failed to run deps", res.stderr)

    def test_makefile_probe_failure_handled_cleanly(self):
        self.put("active/evm/tasks/task-badmk/script/Bad.s.sol", "// bad\n")
        self.put("active/evm/tasks/task-badmk/config/zeronet/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\n")
        self.put("active/evm/tasks/task-badmk/Makefile", "$(error broken makefile)\n")
        res = self.run_cli("build", "--default-commit", COMMIT_A)
        self.assertEqual(res.returncode, 1)
        self.assertIn("Failed to probe Makefile deps for task-badmk (zeronet)", res.stderr)
        self.assertNotIn("Traceback", res.stderr)

    def test_check_subcommand_runs_fmt_then_build_and_propagates_failures(self):
        (self.repo / "active/evm/lib/contracts").mkdir(parents=True)
        self.put("active/evm/tasks/task-a/script/A.s.sol", "// A\n")
        self.put("active/evm/tasks/task-a/test/A.t.sol", "// A test\n")
        self.put("active/evm/tasks/task-a/config/zeronet/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\n")

        ok = self.run_cli("check", "--default-commit", COMMIT_A, "--installed-commit", COMMIT_A)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        calls = self.forge_calls()
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["args"], ["fmt", "--check", "tasks/task-a/script/A.s.sol", "tasks/task-a/test/A.t.sol"])
        self.assertEqual(calls[1]["args"], ["build", "tasks/task-a/script/A.s.sol"])

        self.log.unlink()
        fmt_fail = self.run_cli(
            "check",
            "--default-commit",
            COMMIT_A,
            "--installed-commit",
            COMMIT_A,
            env={"FAKE_FORGE_FAIL": "fmt"},
        )
        self.assertEqual(fmt_fail.returncode, 1)
        self.assertIn("formatting check failed", fmt_fail.stderr)
        # Build must not run if fmt failed.
        self.assertEqual(len(self.forge_calls()), 1)

        self.log.unlink()
        build_fail = self.run_cli(
            "check",
            "--default-commit",
            COMMIT_A,
            "--installed-commit",
            COMMIT_A,
            env={"FAKE_FORGE_FAIL": "build"},
        )
        self.assertEqual(build_fail.returncode, 1)
        self.assertIn("compilation failed", build_fail.stderr)
        self.assertEqual(len(self.forge_calls()), 2)

    def test_oserror_handled_cleanly_in_main(self):
        (self.repo / "active/evm/foundry.toml").unlink()
        self.put("active/evm/tasks/task-a/script/A.s.sol", "// A\n")
        self.put("active/evm/tasks/task-a/config/zeronet/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\n")
        res = self.run_cli("build", "--default-commit", COMMIT_A)
        self.assertEqual(res.returncode, 1)
        self.assertIn("error:", res.stderr)
        self.assertNotIn("Traceback", res.stderr)


if __name__ == "__main__":
    unittest.main()
