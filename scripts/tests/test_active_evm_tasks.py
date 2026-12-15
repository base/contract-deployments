import importlib.util
from contextlib import redirect_stderr
import io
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
import json, os, re, sys
from pathlib import Path

log_path = Path({str(log_path)!r})
cwd = Path.cwd()
lib_entries = sorted(p.name for p in (cwd / "lib").iterdir()) if (cwd / "lib").is_dir() else []
entry = {{
    "cwd": str(cwd),
    "args": sys.argv[1:],
    "foundry_env": sorted(k for k in os.environ if k.startswith("FOUNDRY_")),
    "lc_all": os.environ.get("LC_ALL"),
    "has_foundry_toml": (cwd / "foundry.toml").is_file(),
    "foundry_toml": (cwd / "foundry.toml").read_text(encoding="utf-8") if (cwd / "foundry.toml").is_file() else None,
    "lib_entries": lib_entries,
    "contracts_is_symlink": (cwd / "lib/contracts").is_symlink(),
    "forge_std_is_symlink": (cwd / "lib/forge-std").is_symlink(),
    "has_parent_lib_contracts": (cwd.parent.parent / "lib/contracts").is_dir(),
}}
with log_path.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(entry) + "\\n")
if sys.argv[1:2] == ["install"]:
    for arg in sys.argv[2:]:
        if "@" in arg and not arg.startswith("-"):
            name = arg.rsplit("/", 1)[-1].split("@", 1)[0]
            target = cwd / "lib" / name
            target.mkdir(parents=True, exist_ok=True)
            (target / ".commit").write_text(arg.split("@", 1)[1], encoding="utf-8")
if sys.argv[1:2] == ["build"]:
    (cwd / "out").mkdir(exist_ok=True)
if sys.argv[1:2] == ["config"] and "--json" in sys.argv:
    toml = (cwd / "foundry.toml").read_text(encoding="utf-8") if (cwd / "foundry.toml").is_file() else ""
    if "[[invalid" in toml:
        sys.stderr.write("TOML parse error\\n")
        sys.exit(1)
    match = re.search(r'libs\\s*=\\s*\\[(.*?)\\]', toml, re.S)
    libs = re.findall(r'["\\x27]([^"\\x27]+)["\\x27]', match.group(1)) if match else ["lib"]
    print(json.dumps({{"libs": libs}}))
    sys.exit(0)
if os.environ.get("FAKE_FORGE_FAIL") == sys.argv[1]:
    sys.exit(1)
if os.environ.get("FAKE_FORGE_SLEEP"):
    import time
    time.sleep(float(os.environ["FAKE_FORGE_SLEEP"]))
""",
        encoding="utf-8",
    )
    forge.chmod(forge.stat().st_mode | stat.S_IXUSR)
    return forge


def real_forge_path():
    try:
        return MODULE.resolve_toolchain(ROOT)[0]
    except RuntimeError:
        return None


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
            "BASE_FORGE_DEPS := github.com/foundry-rs/forge-std@1 github.com/Vectorized/solady@1 "
            "github.com/ethereum-optimism/lib-keccak@1\n"
            ".PHONY: deps task-deps bootstrap-mise install-eip712sign clean-lib forge-deps print-base-forge-deps\n"
            "deps: bootstrap-mise install-eip712sign clean-lib forge-deps task-deps\n"
            "bootstrap-mise:\n"
            "\t@echo 'UNEXPECTED bootstrap-mise' >&2; exit 99\n"
            "install-eip712sign:\n"
            "\t@echo 'UNEXPECTED install-eip712sign' >&2; exit 99\n"
            "clean-lib:\n"
            "\t@echo 'UNEXPECTED clean-lib' >&2; exit 99\n"
            "forge-deps:\n"
            "\tcd $(PROJECT_DIR) && $(MISE_EXEC) forge install --no-git $(BASE_FORGE_DEPS) github.com/base/contracts@$(BASE_CONTRACTS_COMMIT)\n"
            "print-base-forge-deps:\n"
            "\t@printf '%s\\n' $(BASE_FORGE_DEPS)\n"
            "task-deps:\n",
            encoding="utf-8",
        )
        self.log = self.base / "forge.log"
        self.forge = make_fake_forge(self.base, self.log)

    def put(self, relpath, content=""):
        path = self.repo / relpath
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def seed_installed_libs(self, commit=COMMIT_A):
        for name in ("forge-std", "solady", "lib-keccak", "contracts"):
            d = self.repo / "active/evm/lib" / name
            d.mkdir(parents=True, exist_ok=True)
            (d / ".marker").write_text(commit if name == "contracts" else name, encoding="utf-8")

    def run_cli(self, *args, env=None, forge=None):
        run_env = os.environ.copy()
        run_env.pop("BASE_CONTRACTS_COMMIT", None)
        if env:
            run_env.update(env)
        cmd = [sys.executable, "-B", str(SCRIPT), *args, "--repo", str(self.repo)]
        if forge is not False:
            cmd.extend(["--forge", str(forge or self.forge)])
        return subprocess.run(cmd, capture_output=True, text=True, env=run_env)

    def forge_calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def test_zero_files_passes_fmt_and_build(self):
        self.put("active/evm/tasks/2026-10-01-common-only/config/zeronet/.env", "")
        fmt = self.run_cli("fmt")
        self.assertEqual(fmt.returncode, 0, fmt.stderr)
        build = self.run_cli("build")
        self.assertEqual(build.returncode, 0, build.stderr)
        self.assertEqual(self.forge_calls(), [])

    def test_parse_env_commit_enforces_40_char_sha(self):
        cases = [
            (f'# comment\nexport BASE_CONTRACTS_COMMIT="{COMMIT_A}" # inline\n', COMMIT_A),
            (f"BASE_CONTRACTS_COMMIT='{COMMIT_A}' # inline\n", COMMIT_A),
            (f"BASE_CONTRACTS_COMMIT={COMMIT_B} # unquoted comment\n", COMMIT_B),
            (f"BASE_CONTRACTS_COMMIT={COMMIT_A.upper()}\n", COMMIT_A),
            ("BASE_CONTRACTS_COMMIT=\n", None),
            ('BASE_CONTRACTS_COMMIT="" # empty quoted\n', None),
        ]
        for idx, (content, expected) in enumerate(cases):
            env_file = self.put(f"active/evm/tasks/t/config/net{idx}/.env", content)
            self.assertEqual(MODULE.parse_env_commit(env_file), expected, content)

        for bad_name, content, pattern in (
            ("unterm1", f'BASE_CONTRACTS_COMMIT="{COMMIT_A}\n', "unterminated quote"),
            ("unterm2", f"BASE_CONTRACTS_COMMIT='{COMMIT_A}\n", "unterminated quote"),
            ("trailing", f'BASE_CONTRACTS_COMMIT="{COMMIT_A}" extra\n', "unexpected trailing text"),
            ("branch", "BASE_CONTRACTS_COMMIT=main\n", "40-character commit SHA"),
            ("short", "BASE_CONTRACTS_COMMIT=385f21a4\n", "40-character commit SHA"),
            ("shell", "BASE_CONTRACTS_COMMIT=$(rm -rf /)\n", "40-character commit SHA"),
        ):
            env_file = self.put(f"active/evm/tasks/t/config/{bad_name}/.env", content)
            with self.assertRaisesRegex(ValueError, pattern):
                MODULE.parse_env_commit(env_file)

    def test_empty_env_commit_or_missing_env_fails_loudly(self):
        task_a = self.repo / "active/evm/tasks/task-a"
        self.put("active/evm/tasks/task-a/script/A.s.sol", "// A\n")
        with self.assertRaisesRegex(ValueError, "no config/\\*/.env found"):
            MODULE.resolve_task_commits(task_a)
        self.put("active/evm/tasks/task-a/config/zeronet/.env", "BASE_CONTRACTS_COMMIT=\n")
        with self.assertRaisesRegex(ValueError, "BASE_CONTRACTS_COMMIT must be set"):
            MODULE.resolve_task_commits(task_a)

    def test_resolve_task_commits_skips_finalized_networks(self):
        task_a = self.repo / "active/evm/tasks/task-a"
        self.put("active/evm/tasks/task-a/script/A.s.sol", "// A\n")
        self.put("active/evm/tasks/task-a/config/zeronet/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\n")
        self.put(
            "active/evm/tasks/task-a/config/zeronet/README.md",
            "# Task\n\nStatus: [EXECUTED](https://hoodi.etherscan.io/tx/0x1)\n",
        )
        # All networks finalized -> skipped rather than resurrecting historical pins or non-task-deps configs.
        self.assertEqual(MODULE.resolve_task_commits(task_a), [])
        res = self.run_cli("build")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("Skipped task-a: all networks EXECUTED or CANCELED", res.stdout)
        self.assertEqual(self.forge_calls(), [])

        # A pending network directory without .env must fail loudly rather than be skipped.
        self.put("active/evm/tasks/task-a/config/sepolia/README.md", "# Task\n\nStatus: READY TO SIGN\n")
        with self.assertRaisesRegex(ValueError, "task-a/sepolia: missing \\.env"):
            MODULE.resolve_task_commits(task_a)
        (task_a / "config/sepolia/README.md").unlink()
        (task_a / "config/sepolia").rmdir()

        # Once a pending network is added on a newer commit, only pending networks are compiled.
        self.put("active/evm/tasks/task-a/config/mainnet/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_B}\n")
        self.put("active/evm/tasks/task-a/config/mainnet/README.md", "# Task\n\nStatus: READY TO SIGN\n")
        self.assertEqual(MODULE.resolve_task_commits(task_a), [(COMMIT_B, ["mainnet"])])


    def test_fmt_covers_src_script_test_and_reports_all_local_tasks(self):
        self.put("active/evm/tasks/task-a/src/Helper.sol", "// H\n")
        self.put("active/evm/tasks/task-a/script/A.s.sol", "// A\n")
        self.put("active/evm/tasks/task-a/test/A.t.sol", "// A test\n")
        self.put("active/evm/tasks/task-local/foundry.toml", "[profile.default]\n")
        self.put("active/evm/tasks/task-local/src/Lib.sol", "// Lib\n")
        self.put("active/evm/tasks/task-local/script/L.s.sol", "// L\n")
        self.put("active/evm/tasks/task-local/test/L.t.sol", "// L test\n")

        res = self.run_cli("fmt")
        self.assertEqual(res.returncode, 0, res.stderr)
        calls = self.forge_calls()
        self.assertEqual(len(calls), 2)
        self.assertEqual(Path(calls[0]["cwd"]).resolve(), (self.repo / "active/evm").resolve())
        self.assertEqual(
            calls[0]["args"],
            ["fmt", "--check", "tasks/task-a/script/A.s.sol", "tasks/task-a/src/Helper.sol", "tasks/task-a/test/A.t.sol"],
        )
        self.assertEqual(Path(calls[1]["cwd"]).resolve(), (self.repo / "active/evm/tasks/task-local").resolve())
        self.assertEqual(calls[1]["args"], ["fmt", "--check", "script/L.s.sol", "src/Lib.sol", "test/L.t.sol"])

        # A shared fmt failure must still check and report local-foundry tasks.
        self.log.unlink()
        fail = self.run_cli("fmt", env={"FAKE_FORGE_FAIL": "fmt"})
        self.assertEqual(fail.returncode, 1)
        self.assertEqual(len(self.forge_calls()), 2)
        self.assertIn("active/evm", fail.stderr)
        self.assertIn("task-local", fail.stderr)

    def test_build_isolates_tasks_reuses_base_libs_and_caches_each_contracts_pin_once(self):
        self.seed_installed_libs(COMMIT_A)
        (self.repo / "active/evm/lib/leaked-extra").mkdir()

        self.put("active/evm/tasks/task-a/script/A.s.sol", "// A\n")
        self.put("active/evm/tasks/task-a/test/A.t.sol", "// A test\n")
        self.put("active/evm/tasks/task-a/config/zeronet/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A.upper()}\n")
        self.put("active/evm/tasks/task-b/script/B.s.sol", "// B\n")
        self.put("active/evm/tasks/task-b/config/zeronet/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_B}\n")
        self.put("active/evm/tasks/task-c/script/C.s.sol", "// C\n")
        self.put("active/evm/tasks/task-c/config/sepolia/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_B}\n")

        # Ambient FOUNDRY_* and BASE_CONTRACTS_COMMIT vars in the caller's shell are ignored/stripped.
        res = self.run_cli(
            "build", "--installed-commit", COMMIT_A,
            env={
                "BASE_CONTRACTS_COMMIT": "not-a-sha",
                "FOUNDRY_PROFILE": "broken-profile",
                "FOUNDRY_LIBS": "wrong-lib",
                "FOUNDRY_OUT": str(self.base / "escaped-out"),
                "LC_ALL": "en_US.UTF-8",
            },
        )
        self.assertEqual(res.returncode, 0, res.stderr)

        calls = self.forge_calls()
        self.assertTrue(all(call["foundry_env"] == [] for call in calls))
        self.assertTrue(all(call["lc_all"] == "en_US.UTF-8" for call in calls))
        self.assertEqual(len(calls), 4)
        self.assertNotEqual(Path(calls[0]["cwd"]).resolve(), (self.repo / "active/evm").resolve())
        self.assertEqual(calls[0]["args"], ["build", "tasks/task-a/script/A.s.sol", "tasks/task-a/test/A.t.sol"])
        self.assertEqual(calls[0]["lib_entries"], ["contracts", "forge-std", "lib-keccak", "solady"])
        self.assertTrue(calls[0]["contracts_is_symlink"])
        self.assertTrue(calls[0]["forge_std_is_symlink"])

        self.assertEqual(calls[1]["args"], ["install", "--no-git", f"github.com/base/contracts@{COMMIT_B}"])
        self.assertEqual(calls[2]["args"], ["build", "tasks/task-b/script/B.s.sol"])
        self.assertEqual(calls[3]["args"], ["build", "tasks/task-c/script/C.s.sol"])
        self.assertNotEqual(calls[2]["cwd"], calls[3]["cwd"])
        self.assertFalse((self.repo / "active/evm/out").exists())

    def test_load_base_forge_deps_reads_real_repo_makefile(self):
        specs = MODULE.load_base_forge_deps(ROOT, MODULE.make_env_for_forge(str(self.forge)))
        names = [name for name, _ in specs]
        self.assertIn("forge-std", names)
        self.assertIn("solady", names)
        self.assertIn("lib-keccak", names)
        self.assertNotIn("contracts", names)
        self.assertEqual(MODULE.dep_dir_name("oz-v4=github.com/OpenZeppelin/openzeppelin-contracts@v4.7.3"), "oz-v4")

    def test_without_installed_commit_ignores_local_lib_dir_and_seeds_cleanly(self):
        # Local active/evm/lib may be stale or patched; without --installed-commit, seed cleanly instead.
        self.seed_installed_libs(COMMIT_A)
        self.put("active/evm/lib/forge-std/.dirty", "stale\n")
        self.put("active/evm/tasks/task-a/script/A.s.sol", "// A\n")
        self.put("active/evm/tasks/task-a/config/zeronet/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\n")
        self.put("active/evm/tasks/task-b/script/B.s.sol", "// B\n")
        self.put("active/evm/tasks/task-b/config/zeronet/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_B}\n")

        res = self.run_cli("build")
        self.assertEqual(res.returncode, 0, res.stderr)
        calls = self.forge_calls()
        self.assertEqual(len(calls), 5)
        self.assertEqual(calls[0]["args"][:2], ["install", "--no-git"])
        self.assertIn("github.com/foundry-rs/forge-std@1", calls[0]["args"])
        self.assertFalse(any("base/contracts" in arg for arg in calls[0]["args"]))
        self.assertEqual(calls[1]["args"], ["install", "--no-git", f"github.com/base/contracts@{COMMIT_A}"])
        self.assertEqual(calls[2]["args"], ["build", "tasks/task-a/script/A.s.sol"])
        self.assertEqual(calls[3]["args"], ["install", "--no-git", f"github.com/base/contracts@{COMMIT_B}"])
        self.assertEqual(calls[4]["args"], ["build", "tasks/task-b/script/B.s.sol"])

    def test_task_deps_ignores_make_info_noise_and_runs_each_custom_network(self):
        self.seed_installed_libs(COMMIT_A)
        trace_file = self.base / "custom-nets.log"
        # Task with $(info ...) noise but empty task-deps stays on the fast symlink path.
        self.put("active/evm/tasks/task-noisy/script/Noisy.s.sol", "// noisy\n")
        self.put("active/evm/tasks/task-noisy/config/zeronet/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\n")
        self.put(
            "active/evm/tasks/task-noisy/Makefile",
            "$(info noisy banner)\ninclude ../../../../Makefile\n",
        )
        # Networks sharing one commit with divergent task-deps each build in isolation so patches are not skipped.
        self.put("active/evm/tasks/task-custom/script/Custom.s.sol", "// custom\n")
        self.put("active/evm/tasks/task-custom/config/mainnet/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\nAPPLY_PATCH=false\n")
        self.put("active/evm/tasks/task-custom/config/zeronet/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\nAPPLY_PATCH=true\n")
        self.put(
            "active/evm/tasks/task-custom/Makefile",
            "include ../../../../Makefile\n"
            "include config/$(TASK_NETWORK)/.env\n"
            "export TASK_NETWORK\n"
            ".PHONY: extra patch\n"
            "task-deps: extra\n"
            "ifeq ($(APPLY_PATCH),true)\n"
            "task-deps: patch\n"
            "endif\n"
            "extra:\n"
            f"\t@echo \"extra:$$TASK_NETWORK\" >> {trace_file}\n"
            "\tcd $(PROJECT_DIR) && $(MISE_EXEC) forge install --no-git github.com/OpenZeppelin/openzeppelin-contracts@abc123\n"
            "patch:\n"
            f"\t@echo \"patch:$$TASK_NETWORK\" >> {trace_file}\n"
            "\ttouch $(PROJECT_DIR)/lib/contracts/.patched\n",
        )

        res = self.run_cli("build", "--installed-commit", COMMIT_A)
        self.assertEqual(res.returncode, 0, res.stderr)
        calls = self.forge_calls()
        self.assertEqual(len(calls), 5)
        self.assertEqual(calls[0]["args"], ["install", "--no-git", "github.com/OpenZeppelin/openzeppelin-contracts@abc123"])
        self.assertEqual(calls[1]["args"], ["build", "tasks/task-custom/script/Custom.s.sol"])
        self.assertFalse(calls[1]["contracts_is_symlink"])
        self.assertEqual(calls[2]["args"], ["install", "--no-git", "github.com/OpenZeppelin/openzeppelin-contracts@abc123"])
        self.assertEqual(calls[3]["args"], ["build", "tasks/task-custom/script/Custom.s.sol"])
        self.assertFalse(calls[3]["contracts_is_symlink"])
        self.assertEqual(calls[4]["args"], ["build", "tasks/task-noisy/script/Noisy.s.sol"])
        self.assertTrue(calls[4]["contracts_is_symlink"])
        self.assertEqual(
            trace_file.read_text(encoding="utf-8").splitlines(),
            ["extra:mainnet", "extra:zeronet", "patch:zeronet"],
        )
        self.assertFalse((self.repo / "active/evm/lib/contracts/.patched").exists())

    def test_conditional_task_deps_builds_once_with_task_deps_and_isolates_libs(self):
        self.seed_installed_libs(COMMIT_A)
        trace_file = self.base / "task-deps.log"
        self.put("active/evm/tasks/task-cond/script/Cond.s.sol", "// cond\n")
        self.put("active/evm/tasks/task-cond/config/mainnet/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\nEXTRA=true\n")
        self.put("active/evm/tasks/task-cond/config/sepolia/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\nEXTRA=false\n")
        self.put("active/evm/tasks/task-cond/config/zeronet/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\nEXTRA=false\n")
        self.put(
            "active/evm/tasks/task-cond/Makefile",
            "include ../../../../Makefile\n"
            "ifneq ($(origin TASK_NETWORK),command line)\n"
            "$(error TASK_NETWORK is required)\n"
            "endif\n"
            "PROJECT_DIR := $(abspath ../..)\n"
            "include config/$(TASK_NETWORK)/.env\n"
            ".PHONY: validate-config apply-all\n"
            "deps: validate-config\n"
            "validate-config:\n"
            "\t@echo 'UNEXPECTED validate-config' >&2; exit 99\n"
            "ifeq ($(EXTRA),true)\n"
            "task-deps: apply-all\n"
            "endif\n"
            "apply-all:\n"
            f"\t@echo $(TASK_NETWORK) >> {trace_file}\n"
            "\tcd $(PROJECT_DIR) && $(MISE_EXEC) forge install --no-git github.com/OpenZeppelin/openzeppelin-contracts@abc123\n"
            "\ttouch $(PROJECT_DIR)/lib/contracts/.patched $(PROJECT_DIR)/lib/forge-std/.patched\n",
        )

        res = self.run_cli(
            "build", "--installed-commit", COMMIT_A,
            env={"MAKEFLAGS": "-w", "MAKELEVEL": "1", "MAKEOVERRIDES": "FOO=bar"},
        )
        self.assertEqual(res.returncode, 0, res.stderr)

        calls = self.forge_calls()
        # Runs one isolated build with mainnet's task-deps rather than a broken plain build missing extra libs.
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["args"], ["install", "--no-git", "github.com/OpenZeppelin/openzeppelin-contracts@abc123"])
        self.assertEqual(calls[1]["args"], ["build", "tasks/task-cond/script/Cond.s.sol"])
        self.assertFalse(calls[1]["contracts_is_symlink"])
        self.assertFalse(calls[1]["forge_std_is_symlink"])
        self.assertEqual(trace_file.read_text(encoding="utf-8").splitlines(), ["mainnet"])
        self.assertFalse((self.repo / "active/evm/lib/contracts/.patched").exists())
        self.assertFalse((self.repo / "active/evm/lib/forge-std/.patched").exists())
        self.assertIn("Skipping task-cond plain sibling network(s) sepolia", res.stdout)

    def test_local_foundry_compiles_all_task_files_and_detects_lib_wiring(self):
        self.seed_installed_libs(COMMIT_A)
        local_toml = '# previously used ../../lib\n[profile.default]\nsrc = "script"\ntest = "test"\nlibs = ["lib"]\n'
        self.put("active/evm/tasks/task-local/foundry.toml", local_toml)
        self.put("active/evm/tasks/task-local/src/Helper.sol", "// helper\n")
        self.put("active/evm/tasks/task-local/script/Deploy.s.sol", "// deploy\n")
        self.put("active/evm/tasks/task-local/test/Deploy.t.sol", "// test\n")
        self.put("active/evm/tasks/task-local/config/sepolia/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\n")

        res = self.run_cli("build", "--installed-commit", COMMIT_A, env={"FOUNDRY_LIBS": "../../lib"})
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(all(c["foundry_env"] == [] for c in self.forge_calls()))
        build_calls = [c for c in self.forge_calls() if c["args"][:1] == ["build"]]
        self.assertEqual(len(build_calls), 1)
        self.assertEqual(build_calls[0]["args"][:2], ["build", "--out"])
        self.assertIn("--cache-path", build_calls[0]["args"])
        self.assertEqual(build_calls[0]["args"][-3:], ["script/Deploy.s.sol", "src/Helper.sol", "test/Deploy.t.sol"])
        self.assertEqual(build_calls[0]["lib_entries"], ["contracts", "forge-std", "lib-keccak", "solady"])

        # When libs = ["../../lib"], no duplicate task/lib symlink is created.
        self.log.unlink()
        self.put(
            "active/evm/tasks/task-local/foundry.toml",
            '[profile.default]\nsrc = "script"\ntest = "test"\nlibs = ["../../lib"]\n',
        )
        res2 = self.run_cli("build", "--installed-commit", COMMIT_A)
        self.assertEqual(res2.returncode, 0, res2.stderr)
        build_calls2 = [c for c in self.forge_calls() if c["args"][:1] == ["build"]]
        self.assertEqual(len(build_calls2), 1)
        self.assertEqual(build_calls2[0]["lib_entries"], [])
        self.assertTrue(build_calls2[0]["has_parent_lib_contracts"])

        # When libs lists both "lib" and "../../lib", do not expose tmp/lib twice.
        self.log.unlink()
        self.put(
            "active/evm/tasks/task-local/foundry.toml",
            '[profile.default]\nsrc = "script"\ntest = "test"\nlibs = ["lib", "../../lib"]\n',
        )
        res_both = self.run_cli("build", "--installed-commit", COMMIT_A)
        self.assertEqual(res_both.returncode, 0, res_both.stderr)
        build_calls_both = [c for c in self.forge_calls() if c["args"][:1] == ["build"]]
        self.assertEqual(len(build_calls_both), 1)
        self.assertEqual(build_calls_both[0]["lib_entries"], [])
        self.assertTrue(build_calls_both[0]["has_parent_lib_contracts"])

        # Invalid foundry.toml fails loudly via forge config --json without a Python traceback.
        self.put("active/evm/tasks/task-local/foundry.toml", "[[invalid\n")
        bad_toml = self.run_cli("build", "--installed-commit", COMMIT_A)
        self.assertEqual(bad_toml.returncode, 1)
        self.assertIn("invalid foundry.toml", bad_toml.stderr)
        self.assertNotIn("Traceback", bad_toml.stderr)

    def test_timeout_helpers_fail_cleanly_without_traceback(self):
        buf = io.StringIO()
        with redirect_stderr(buf):
            rc = MODULE.run_checked(
                [str(self.forge), "build"],
                "Timed-out build",
                timeout=0.05,
                env={**os.environ, "FAKE_FORGE_SLEEP": "1"},
            )
        self.assertEqual(rc, 1)
        self.assertIn("::error::Timed-out build (timed out after 0.05s)", buf.getvalue())
        with self.assertRaisesRegex(RuntimeError, r"Probe timed out after 0\.05s"):
            MODULE.run_subprocess(
                [str(self.forge), "build"],
                timeout=0.05,
                label="Probe",
                env={**os.environ, "FAKE_FORGE_SLEEP": "1"},
            )

    def test_standalone_makefile_without_task_deps_is_tolerated(self):
        self.seed_installed_libs(COMMIT_A)
        self.put("active/evm/tasks/task-standalone/script/S.s.sol", "// standalone\n")
        self.put("active/evm/tasks/task-standalone/config/zeronet/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\n")
        self.put("active/evm/tasks/task-standalone/Makefile", "all:\n\t@true\n")
        standalone = self.run_cli("build", "--installed-commit", COMMIT_A)
        self.assertEqual(standalone.returncode, 0, standalone.stderr)
        self.assertEqual([c["args"] for c in self.forge_calls()], [["build", "tasks/task-standalone/script/S.s.sol"]])

    def test_missing_task_deps_prerequisite_fails_loudly(self):
        self.seed_installed_libs(COMMIT_A)
        self.put("active/evm/tasks/task-typo/script/T.s.sol", "// typo\n")
        self.put("active/evm/tasks/task-typo/config/zeronet/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\n")
        self.put(
            "active/evm/tasks/task-typo/Makefile",
            "include ../../../../Makefile\ntask-deps: nonexistent-target\n",
        )
        res = self.run_cli("build", "--installed-commit", COMMIT_A)
        self.assertEqual(res.returncode, 1)
        self.assertIn("Failed to probe task-deps", res.stderr)
        self.assertIn("nonexistent-target", res.stderr)
        self.assertEqual(self.forge_calls(), [])

    def test_lib_cache_memoizes_failed_installs_across_tasks(self):
        self.seed_installed_libs(COMMIT_A)
        self.put("active/evm/tasks/task-a/script/A.s.sol", "// A\n")
        self.put("active/evm/tasks/task-a/config/zeronet/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_B}\n")
        self.put("active/evm/tasks/task-b/script/B.s.sol", "// B\n")
        self.put("active/evm/tasks/task-b/config/sepolia/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_B}\n")
        res = self.run_cli("build", "--installed-commit", COMMIT_A, env={"FAKE_FORGE_FAIL": "install"})
        self.assertEqual(res.returncode, 1)
        self.assertIn(f"Failed to install base/contracts@{COMMIT_B}", res.stderr)
        install_calls = [c for c in self.forge_calls() if c["args"][:1] == ["install"]]
        self.assertEqual(len(install_calls), 1)
        # Without --installed-commit, a base Foundry dependency install failure is also memoized.
        self.log.unlink()
        res_base = self.run_cli("build", env={"FAKE_FORGE_FAIL": "install"})
        self.assertEqual(res_base.returncode, 1)
        self.assertIn("Failed to install base Foundry dependencies", res_base.stderr)
        base_install_calls = [c for c in self.forge_calls() if c["args"][:1] == ["install"]]
        self.assertEqual(len(base_install_calls), 1)

    def test_build_reports_all_failing_tasks_and_emits_task_deps_hint(self):
        self.seed_installed_libs(COMMIT_A)
        self.put("active/evm/tasks/task-a/script/A.s.sol", "// A\n")
        self.put("active/evm/tasks/task-a/config/zeronet/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\n")
        self.put("active/evm/tasks/task-a/Makefile", "include ../../../../Makefile\n")
        self.put("active/evm/tasks/task-b/script/B.s.sol", "// B\n")
        self.put("active/evm/tasks/task-b/config/zeronet/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\n")
        self.put("active/evm/tasks/task-b/Makefile", "include ../../../../Makefile\n")

        fmt_fail = self.run_cli("check", "--installed-commit", COMMIT_A, env={"FAKE_FORGE_FAIL": "fmt"})
        self.assertEqual(fmt_fail.returncode, 1)
        self.assertEqual(len(self.forge_calls()), 1)

        self.log.unlink()
        build_fail = self.run_cli("check", "--installed-commit", COMMIT_A, env={"FAKE_FORGE_FAIL": "build"})
        self.assertEqual(build_fail.returncode, 1)
        self.assertIn("task-a", build_fail.stderr)
        self.assertIn("task-b", build_fail.stderr)
        self.assertIn("task-deps:", build_fail.stderr)
        # 1 fmt call + 2 build calls (both tasks attempted despite first failing).
        self.assertEqual(len(self.forge_calls()), 3)

        # Task-level errors (broken Makefile / empty env commit) do not abort checking subsequent tasks.
        self.log.unlink()
        self.put("active/evm/tasks/task-a/Makefile", "$(error broken makefile)\n")
        bad_mk = self.run_cli("build", "--installed-commit", COMMIT_A)
        self.assertEqual(bad_mk.returncode, 1)
        self.assertIn("Failed to probe task-deps", bad_mk.stderr)
        self.assertNotIn("Traceback", bad_mk.stderr)
        self.assertEqual([c["args"] for c in self.forge_calls()], [["build", "tasks/task-b/script/B.s.sol"]])

        # An install error on the first commit does not abort checking a later commit of the same task.
        self.log.unlink()
        self.seed_installed_libs(COMMIT_B)
        self.put("active/evm/tasks/task-a/Makefile", "include ../../../../Makefile\n")
        self.put("active/evm/tasks/task-a/config/mainnet/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_B}\n")
        partial = self.run_cli("build", "--installed-commit", COMMIT_B, env={"FAKE_FORGE_FAIL": "install"})
        self.assertEqual(partial.returncode, 1)
        self.assertIn(f"Failed to install base/contracts@{COMMIT_A}", partial.stderr)
        self.assertIn(["build", "tasks/task-a/script/A.s.sol"], [c["args"] for c in self.forge_calls()])

    def test_resolve_forge_requires_mise_and_never_falls_back_to_unpinned_forge(self):
        bin_dir = self.base / "bin"
        bin_dir.mkdir()
        unpinned_forge = bin_dir / "forge"
        unpinned_forge.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        unpinned_forge.chmod(unpinned_forge.stat().st_mode | stat.S_IXUSR)

        # Missing mise -> error instead of silently using unpinned forge on PATH.
        no_mise = self.run_cli("fmt", forge=False, env={"PATH": str(bin_dir), "HOME": str(self.base)})
        self.assertEqual(no_mise.returncode, 1)
        self.assertIn("mise not found", no_mise.stderr)
        self.assertIn("make bootstrap-mise", no_mise.stderr)

        # Failing mise -> error instead of silently using unpinned forge on PATH.
        fake_mise = bin_dir / "mise"
        fake_mise.write_text("#!/bin/sh\necho 'mise.toml is not trusted' >&2\nexit 1\n", encoding="utf-8")
        fake_mise.chmod(fake_mise.stat().st_mode | stat.S_IXUSR)
        res = self.run_cli("fmt", forge=False, env={"PATH": str(bin_dir), "HOME": str(self.base)})
        self.assertEqual(res.returncode, 1)
        self.assertIn("mise failed to resolve pinned forge", res.stderr)
        self.assertIn("make bootstrap-mise", res.stderr)

        # Failing mise bin-paths -> error instead of silently falling back to unpinned tools on PATH.
        fake_mise.write_text(
            "#!/bin/sh\n"
            "case \"$*\" in\n"
            "  *\"which forge\"*) echo \"" + str(unpinned_forge) + "\" ;;\n"
            "  *\"bin-paths\"*) echo 'bin-paths failed' >&2; exit 1 ;;\n"
            "esac\n",
            encoding="utf-8",
        )
        res_bins = self.run_cli("fmt", forge=False, env={"PATH": str(bin_dir), "HOME": str(self.base)})
        self.assertEqual(res_bins.returncode, 1)
        self.assertIn("mise failed to resolve pinned tool paths", res_bins.stderr)
        self.assertIn("make bootstrap-mise", res_bins.stderr)


class RealForgeIntegrationTest(unittest.TestCase):
    """Verify real forge resolves src/ remapping, symlinked libs, task-deps patches, and local foundry.toml."""

    def setUp(self):
        forge = real_forge_path()
        if not forge:
            if os.environ.get("CI"):
                self.fail("real forge binary must be available in CI")
            self.skipTest("real forge binary not available")
        self.forge = forge
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.repo = self.base / "repo"
        (self.repo / "active/evm/tasks").mkdir(parents=True)
        (self.repo / "active/evm/script/common").mkdir(parents=True)
        (self.repo / "active/evm/foundry.toml").write_text(
            (ROOT / "active/evm/foundry.toml").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        (self.repo / "Makefile").write_text(
            "BASE_FORGE_DEPS := github.com/foundry-rs/forge-std@1 github.com/Vectorized/solady@1 "
            "github.com/ethereum-optimism/lib-keccak@1\n"
            ".PHONY: deps task-deps forge-deps print-base-forge-deps\n"
            "deps: forge-deps task-deps\n"
            "forge-deps:\n"
            "\tcd $(PROJECT_DIR) && $(MISE_EXEC) forge install --no-git $(BASE_FORGE_DEPS) github.com/base/contracts@$(BASE_CONTRACTS_COMMIT)\n"
            "print-base-forge-deps:\n"
            "\t@printf '%s\\n' $(BASE_FORGE_DEPS)\n"
            "task-deps:\n",
            encoding="utf-8",
        )
        for name in ("solady", "lib-keccak"):
            (self.repo / "active/evm/lib" / name).mkdir(parents=True)
        self.put(
            "active/evm/lib/forge-std/src/ScriptBase.sol",
            "// SPDX-License-Identifier: MIT\npragma solidity 0.8.15;\n\nabstract contract ScriptBase {}\n",
        )
        self.put(
            "active/evm/lib/forge-std/src/Script.sol",
            '// SPDX-License-Identifier: MIT\npragma solidity 0.8.15;\n\nimport {ScriptBase} from "./ScriptBase.sol";\n\n'
            "abstract contract Script is ScriptBase {}\n",
        )
        self.put(
            "active/evm/lib/contracts/src/Counter.sol",
            "// SPDX-License-Identifier: MIT\npragma solidity 0.8.15;\n\nlibrary Counter {\n"
            "    function version() internal pure returns (uint256) {\n        return 1;\n    }\n}\n",
        )
        self.put(
            "active/evm/script/common/SharedHelper.sol",
            "// SPDX-License-Identifier: MIT\npragma solidity 0.8.15;\n\nlibrary SharedHelper {\n"
            "    function offset() internal pure returns (uint256) {\n        return 0;\n    }\n}\n",
        )
        self.put(
            "active/evm/script/common/Shared.sol",
            "// SPDX-License-Identifier: MIT\npragma solidity 0.8.15;\n\n"
            'import {Counter} from "src/Counter.sol";\n'
            'import {SharedHelper} from "./SharedHelper.sol";\n\n'
            "abstract contract Shared {\n    function sharedVersion() internal pure returns (uint256) {\n"
            "        return Counter.version() + SharedHelper.offset();\n    }\n}\n",
        )

    def put(self, relpath, content):
        path = self.repo / relpath
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), *args, "--repo", str(self.repo), "--forge", self.forge],
            capture_output=True,
            text=True,
        )

    def test_real_forge_standard_task_src_remapping_task_deps_and_local_foundry(self):
        # 1) Standard task importing active/evm/script/common/Shared.sol (which uses `src/Counter.sol`).
        self.put("active/evm/tasks/task-std/config/zeronet/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\n")
        self.put(
            "active/evm/tasks/task-std/script/Run.s.sol",
            "// SPDX-License-Identifier: MIT\npragma solidity 0.8.15;\n\n"
            'import {Shared} from "../../../script/common/Shared.sol";\n\n'
            "contract Run is Shared {\n    function run() external pure returns (uint256) {\n"
            "        return sharedVersion();\n    }\n}\n",
        )
        self.put(
            "active/evm/tasks/task-std/test/Run.t.sol",
            "// SPDX-License-Identifier: MIT\npragma solidity 0.8.15;\n\n"
            'import {Run} from "../script/Run.s.sol";\n\n'
            "contract RunTest {\n    Run internal target;\n}\n",
        )

        # 2) Task with local foundry.toml (`libs = ["../../lib"]`) and task-deps patching lib/.
        self.put("active/evm/tasks/task-patched/config/sepolia/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\n")
        self.put(
            "active/evm/tasks/task-patched/foundry.toml",
            '[profile.default]\nsrc = "script"\ntest = "test"\nout = "custom_out"\ncache_path = "custom_cache"\nlibs = ["../../lib"]\n'
            'auto_detect_solc = true\nremappings = [\n'
            '    "forge-std/=../../lib/forge-std/src/",\n'
            '    "@base-contracts/=../../lib/contracts/",\n'
            '    "interfaces/=../../lib/contracts/interfaces/",\n'
            "]\n",
        )
        self.put(
            "active/evm/tasks/task-patched/src/LocalHelper.sol",
            "// SPDX-License-Identifier: MIT\npragma solidity 0.8.15;\n\n"
            "library LocalHelper {\n    function value() internal pure returns (uint256) {\n        return 42;\n    }\n}\n",
        )
        self.put(
            "active/evm/tasks/task-patched/Makefile",
            "include ../../../../Makefile\n"
            "ifneq ($(origin TASK_NETWORK),command line)\n"
            "$(error TASK_NETWORK is required)\n"
            "endif\n"
            ".PHONY: apply-patch\n"
            "task-deps: apply-patch\n"
            "apply-patch:\n"
            "\tprintf '// SPDX-License-Identifier: MIT\\npragma solidity 0.8.15;\\n"
            "library Patched { function ok() internal pure returns (bool) { return true; } }\\n' "
            "> $(PROJECT_DIR)/lib/contracts/src/Patched.sol\n"
            "\ttouch $(PROJECT_DIR)/lib/forge-std/.touched\n",
        )
        self.put(
            "active/evm/tasks/task-patched/script/DeployPatched.s.sol",
            "// SPDX-License-Identifier: MIT\npragma solidity 0.8.15;\n\n"
            'import {Script} from "forge-std/Script.sol";\n'
            'import {Patched} from "@base-contracts/src/Patched.sol";\n\n'
            "contract DeployPatched is Script {\n    function run() external pure returns (bool) {\n"
            "        return Patched.ok();\n    }\n}\n",
        )
        self.put(
            "active/evm/tasks/task-patched/test/DeployPatched.t.sol",
            "// SPDX-License-Identifier: MIT\npragma solidity 0.8.15;\n\n"
            'import {DeployPatched} from "../script/DeployPatched.s.sol";\n'
            'import {LocalHelper} from "../src/LocalHelper.sol";\n\n'
            "contract DeployPatchedTest {\n    DeployPatched internal target;\n\n"
            "    function helperValue() external pure returns (uint256) {\n        return LocalHelper.value();\n    }\n}\n",
        )

        # 3) Task with local foundry.toml using default `libs = ["lib"]`.
        self.put("active/evm/tasks/task-local-lib/config/sepolia/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\n")
        self.put(
            "active/evm/tasks/task-local-lib/foundry.toml",
            '[profile.default]\nsrc = "script"\nlibs = ["lib"]\nauto_detect_solc = true\n'
            'remappings = ["forge-std/=lib/forge-std/src/", "src/=lib/contracts/src/"]\n',
        )
        self.put(
            "active/evm/tasks/task-local-lib/script/LocalLib.s.sol",
            "// SPDX-License-Identifier: MIT\npragma solidity 0.8.15;\n\n"
            'import {Script} from "forge-std/Script.sol";\n'
            'import {Counter} from "src/Counter.sol";\n\n'
            "contract LocalLib is Script {\n    function run() external pure returns (uint256) {\n"
            "        return Counter.version();\n    }\n}\n",
        )

        # 4) Task with local foundry.toml using `libs = ["../../lib"]`, `allow_paths = ["../.."]`, and no task-deps.
        #    Verifies relative imports inside both forge-std (`./ScriptBase.sol`) and ../../script/ (`./SharedHelper.sol`).
        self.put("active/evm/tasks/task-local-parent-lib/config/sepolia/.env", f"BASE_CONTRACTS_COMMIT={COMMIT_A}\n")
        self.put(
            "active/evm/tasks/task-local-parent-lib/foundry.toml",
            '[profile.default]\nsrc = "script"\nlibs = ["../../lib"]\nallow_paths = ["../.."]\nauto_detect_solc = true\n'
            'remappings = [\n'
            '    "forge-std/=../../lib/forge-std/src/",\n'
            '    "@base-contracts/=../../lib/contracts/",\n'
            '    "src/=../../lib/contracts/src/",\n'
            '    "common/=../../script/common/",\n'
            ']\n',
        )
        self.put(
            "active/evm/tasks/task-local-parent-lib/script/LocalParentLib.s.sol",
            "// SPDX-License-Identifier: MIT\npragma solidity 0.8.15;\n\n"
            'import {Script} from "forge-std/Script.sol";\n'
            'import {Counter} from "@base-contracts/src/Counter.sol";\n'
            'import {Shared} from "common/Shared.sol";\n\n'
            "contract LocalParentLib is Script, Shared {\n    function run() external pure returns (uint256) {\n"
            "        return Counter.version() + sharedVersion();\n    }\n}\n",
        )

        res = self.run_cli("check", "--installed-commit", COMMIT_A)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertNotIn("Unable to resolve imports", res.stdout + res.stderr)
        # Neither active/evm/out nor active/evm/lib/* may be mutated.
        self.assertFalse((self.repo / "active/evm/out").exists())
        self.assertFalse((self.repo / "active/evm/lib/contracts/src/Patched.sol").exists())
        self.assertFalse((self.repo / "active/evm/lib/forge-std/.touched").exists())
        self.assertFalse((self.repo / "active/evm/tasks/task-patched/custom_out").exists())
        self.assertFalse((self.repo / "active/evm/tasks/task-patched/custom_cache").exists())
        self.assertFalse((self.repo / "active/evm/tasks/task-local-lib/lib").exists())


if __name__ == "__main__":
    unittest.main()
