from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import stat
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from scripts.tests.helpers import copy_ops_fixture

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("forge_deps", ROOT / "scripts/forge-deps.py")
FORGE_DEPS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(FORGE_DEPS)

BASE_DEPS = (
    "github.com/foundry-rs/forge-std@0844d7e1fc5e60d77b68e469bff60265f236c398",
    "github.com/Vectorized/solady@502cc1ea718e6fa73b380635ee0868b0740595f0",
)
COMMIT_A = "385f21a41f277d287db92fffe88dca41299162ea"
COMMIT_B = "8c21f6d08a36b4059ae2bb8938f1e7e758a0e962"


def resolve_pinned_forge() -> str | None:
    """Return pinned forge path via mise, or None when mise/forge is unavailable."""
    mise = shutil.which("mise") or str(Path.home() / ".local/bin/mise")
    if not (Path(mise).is_file() and os.access(mise, os.X_OK)):
        return None
    which = subprocess.run([mise, "-C", str(ROOT), "which", "forge"], text=True, capture_output=True)
    if which.returncode != 0 or not which.stdout.strip():
        return None
    return which.stdout.strip()


def write_fake_forge_wrapper(
    directory: Path,
    log_path: Path,
    *,
    delay_seconds: float = 0.0,
    skip_dirs: tuple[str, ...] = (),
    ready_file: Path | None = None,
    child_pid_file: Path | None = None,
) -> Path:
    """Write a stub wrapper invoked as `MISE_EXEC='python3 <wrapper>'`."""
    wrapper = directory / "fake-mise-exec.py"
    wrapper.write_text(
        f"""#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys
import time

log_path = Path({str(log_path)!r})
args = sys.argv[1:]
ready_file = {str(ready_file)!r} if {ready_file is not None!r} else None
if ready_file:
    Path(ready_file).write_text(os.getcwd(), encoding="utf-8")
child_pid_file = {str(child_pid_file)!r} if {child_pid_file is not None!r} else None
if child_pid_file:
    import subprocess
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    Path(child_pid_file).write_text(str(child.pid), encoding="utf-8")

delay = {delay_seconds!r}
if delay:
    time.sleep(delay)

with log_path.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({{
        "cwd": os.getcwd(),
        "args": args,
        "has_foundry_toml": Path("foundry.toml").is_file(),
        "foundry_toml": Path("foundry.toml").read_text(encoding="utf-8") if Path("foundry.toml").is_file() else None,
        "foundry_env": sorted(k for k in os.environ if k.startswith("FOUNDRY_")),
    }}) + "\\n")

assert args[:3] == ["forge", "install", "--no-git"], f"unexpected args: {{args}}"
specs = args[3:]
commit = specs[-1].split("@", 1)[1]
skip = set({list(skip_dirs)!r})
lib = Path("lib")

def dep_name(spec):
    head = spec.split("/", 1)[0]
    return (head.split("=", 1)[0] if "=" in head else spec.rsplit("/", 1)[-1].split("@", 1)[0]).removesuffix(".git")

for spec in specs:
    name = dep_name(spec)
    if name in skip:
        continue
    (lib / name / "src").mkdir(parents=True, exist_ok=True)
    if name == "contracts":
        (lib / name / "src" / "Pin.sol").write_text(
            f"// SPDX-License-Identifier: MIT\\npragma solidity 0.8.15;\\nlibrary Pin {{{{ uint256 constant ID = 0x{{commit[:8]}}; }}}}\\n",
            encoding="utf-8",
        )
    elif name == "forge-std":
        (lib / name / "src" / "Std.sol").write_text(
            "// SPDX-License-Identifier: MIT\\npragma solidity 0.8.15;\\nlibrary Std {{}}\\n",
            encoding="utf-8",
        )
    else:
        (lib / name / "src" / "Marker.sol").write_text(
            f"// SPDX-License-Identifier: MIT\\npragma solidity 0.8.15;\\n// {{name}}\\n",
            encoding="utf-8",
        )
""",
        encoding="utf-8",
    )
    return wrapper


def read_calls(log_path: Path) -> list[dict]:
    if not log_path.exists():
        return []
    return [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]


class ForgeDepsUnitTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.repo_root = self.tmp / "repo"
        self.repo_root.mkdir()
        self.project = self.repo_root / "active/evm"
        self.project.mkdir(parents=True)
        (self.project / "foundry.toml").write_text("[profile.default]\nlibs = ['lib']\n", encoding="utf-8")
        self.cache_dir = self.repo_root / ".deps"
        self.log = self.tmp / "calls.jsonl"
        self.wrapper = write_fake_forge_wrapper(self.tmp, self.log)
        self.mise_exec = f"{sys.executable} {self.wrapper}"

    def run_cli(
        self,
        *extra_args,
        commit=COMMIT_A,
        deps=BASE_DEPS,
        project=None,
        cache_dir=None,
        mise_exec=None,
        repo_root=None,
    ):
        proj = project or self.project
        args = [
            "--repo-root",
            str(repo_root or self.repo_root),
            "--project-dir",
            str(proj),
            "--commit",
            commit,
            "--mise-exec",
            self.mise_exec if mise_exec is None else mise_exec,
        ]
        if cache_dir is not None:
            args.extend(["--cache-dir", str(cache_dir)])
        args.extend(extra_args)
        args.extend(deps)
        return FORGE_DEPS.main(args)

    def test_cache_miss_then_hit_and_isolated_lib_copy(self):
        rc1 = self.run_cli()
        self.assertEqual(rc1, 0)
        calls = read_calls(self.log)
        self.assertEqual(len(calls), 1)
        # Installed inside a sibling temp dir under repo-root .deps/, outside active/evm/.
        self.assertEqual(Path(calls[0]["cwd"]).parent.resolve(), self.cache_dir.resolve())
        self.assertTrue(Path(calls[0]["cwd"]).name.startswith(".tmp-"))
        self.assertTrue(calls[0]["has_foundry_toml"])
        self.assertFalse((self.project / ".deps").exists())

        key = FORGE_DEPS.compute_cache_key(COMMIT_A, BASE_DEPS)
        slot = self.cache_dir / key
        self.assertTrue((slot / ".complete").is_file())
        marker = json.loads((slot / ".complete").read_text(encoding="utf-8"))
        self.assertEqual(marker["commit"], COMMIT_A)
        self.assertEqual(marker["expected_dirs"], ["forge-std", "solady", "contracts"])
        self.assertRegex(marker["tree_sha256"], r"^[0-9a-f]{64}$")
        self.assertTrue((slot / "lib" / "contracts" / "src" / "Pin.sol").is_file())
        self.assertTrue((slot / "lib" / "solady" / "src" / "Marker.sol").is_file())

        # No leftover temp dirs or copied foundry.toml inside cache slot.
        entries = [p.name for p in self.cache_dir.iterdir()]
        self.assertEqual([name for name in entries if not name.endswith(".lock")], [key])
        self.assertFalse(any(name.startswith((".tmp-", ".stale-")) for name in entries))
        self.assertFalse((slot / "foundry.toml").exists())

        lib = self.project / "lib"
        self.assertTrue(lib.is_dir())
        self.assertFalse(lib.is_symlink())
        self.assertTrue((lib / "contracts" / "src" / "Pin.sol").is_file())

        # Second invocation (including uppercase hex SHA) is a cache hit and skips forge install completely.
        rc2 = self.run_cli(commit=COMMIT_A.upper())
        self.assertEqual(rc2, 0)
        self.assertEqual(len(read_calls(self.log)), 1)

    def test_corrupted_cache_slot_fails_digest_check_and_reinstalls(self):
        self.assertEqual(self.run_cli(commit=COMMIT_A), 0)
        self.assertEqual(len(read_calls(self.log)), 1)

        key = FORGE_DEPS.compute_cache_key(COMMIT_A, BASE_DEPS)
        cached_pin = self.cache_dir / key / "lib/contracts/src/Pin.sol"
        original_content = cached_pin.read_text(encoding="utf-8")

        # Tamper directly with a file inside the cache slot.
        cached_pin.write_text("// tampered\n", encoding="utf-8")

        # Next run detects the tree SHA-256 mismatch, evicts, and reinstalls cleanly.
        self.assertEqual(self.run_cli(commit=COMMIT_A), 0)
        self.assertEqual(len(read_calls(self.log)), 2)
        self.assertEqual(cached_pin.read_text(encoding="utf-8"), original_content)
        self.assertEqual((self.project / "lib/contracts/src/Pin.sol").read_text(encoding="utf-8"), original_content)

    def test_partial_install_missing_expected_dep_fails_and_is_not_cached(self):
        partial_log = self.tmp / "partial-calls.jsonl"
        partial_wrapper = write_fake_forge_wrapper(self.tmp, partial_log, skip_dirs=("solady",))
        rc = self.run_cli(commit=COMMIT_A, mise_exec=f"{sys.executable} {partial_wrapper}")
        self.assertEqual(rc, 1)

        key = FORGE_DEPS.compute_cache_key(COMMIT_A, BASE_DEPS)
        slot = self.cache_dir / key
        self.assertFalse(slot.exists())
        self.assertFalse((self.project / "lib").exists())

    def test_no_cache_bypasses_and_does_not_populate_cache(self):
        self.assertEqual(self.run_cli("--no-cache", commit=COMMIT_A), 0)
        self.assertEqual(len(read_calls(self.log)), 1)
        self.assertFalse(self.cache_dir.exists())
        self.assertTrue((self.project / "lib/contracts/src/Pin.sol").is_file())

        # A second --no-cache call always performs a fresh install.
        self.assertEqual(self.run_cli("--no-cache", commit=COMMIT_A), 0)
        self.assertEqual(len(read_calls(self.log)), 2)
        self.assertFalse(self.cache_dir.exists())

    def test_switching_commits_preserves_both_caches(self):
        self.assertEqual(self.run_cli(commit=COMMIT_A), 0)
        self.assertEqual(self.run_cli(commit=COMMIT_B), 0)
        self.assertEqual(len(read_calls(self.log)), 2)

        key_a = FORGE_DEPS.compute_cache_key(COMMIT_A, BASE_DEPS)
        key_b = FORGE_DEPS.compute_cache_key(COMMIT_B, BASE_DEPS)
        self.assertIn(COMMIT_B[:8], (self.project / "lib/contracts/src/Pin.sol").read_text(encoding="utf-8"))

        # Switch back to COMMIT_A: cache hit, no additional forge install.
        self.assertEqual(self.run_cli(commit=COMMIT_A), 0)
        self.assertEqual(len(read_calls(self.log)), 2)
        self.assertIn(COMMIT_A[:8], (self.project / "lib/contracts/src/Pin.sol").read_text(encoding="utf-8"))
        self.assertTrue((self.cache_dir / key_a / ".complete").is_file())
        self.assertTrue((self.cache_dir / key_b / ".complete").is_file())

    def test_lib_mutations_never_corrupt_shared_cache(self):
        self.assertEqual(self.run_cli(commit=COMMIT_A), 0)
        key = FORGE_DEPS.compute_cache_key(COMMIT_A, BASE_DEPS)
        cached_pin = self.cache_dir / key / "lib/contracts/src/Pin.sol"
        original_content = cached_pin.read_text(encoding="utf-8")

        lib = self.project / "lib"
        self.assertFalse(lib.is_symlink())
        self.assertTrue(lib.is_dir())

        # Mutate active lib/ (modifying an existing file and adding an extra library).
        (lib / "contracts/src/Pin.sol").write_text("// patched\n", encoding="utf-8")
        (lib / "extra-lib").mkdir()
        (lib / "extra-lib/Extra.sol").write_text("// extra\n", encoding="utf-8")

        # Shared cache slot must remain completely untouched.
        self.assertEqual(cached_pin.read_text(encoding="utf-8"), original_content)
        self.assertFalse((self.cache_dir / key / "lib/extra-lib").exists())

        # Re-activating restores a clean isolated copy from the uncorrupted cache without re-installing.
        self.assertEqual(self.run_cli(commit=COMMIT_A), 0)
        self.assertEqual(len(read_calls(self.log)), 1)
        self.assertFalse(lib.is_symlink())
        self.assertEqual((lib / "contracts/src/Pin.sol").read_text(encoding="utf-8"), original_content)
        self.assertFalse((lib / "extra-lib").exists())

    def test_project_without_foundry_toml_still_roots_temp_install(self):
        no_toml_project = self.tmp / "no-toml-project"
        no_toml_project.mkdir()
        self.assertEqual(self.run_cli(project=no_toml_project), 0)
        calls = read_calls(self.log)
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0]["has_foundry_toml"])
        key = FORGE_DEPS.compute_cache_key(COMMIT_A, BASE_DEPS)
        self.assertFalse((self.cache_dir / key / "foundry.toml").exists())

    def test_incomplete_cache_slot_is_recovered(self):
        key = FORGE_DEPS.compute_cache_key(COMMIT_A, BASE_DEPS)
        slot = self.cache_dir / key
        (slot / "lib").mkdir(parents=True)
        (slot / "lib/partial").write_text("corrupt", encoding="utf-8")
        # Deliberately omit .complete marker.

        self.assertEqual(self.run_cli(commit=COMMIT_A), 0)
        self.assertEqual(len(read_calls(self.log)), 1)
        self.assertTrue((slot / ".complete").is_file())
        self.assertFalse((slot / "lib/partial").exists())
        self.assertTrue((slot / "lib/contracts/src/Pin.sol").is_file())

    def test_stale_non_directory_slot_is_evicted_cleanly(self):
        key = FORGE_DEPS.compute_cache_key(COMMIT_A, BASE_DEPS)
        self.cache_dir.mkdir(parents=True)
        slot = self.cache_dir / key
        slot.write_text("stale file", encoding="utf-8")

        self.assertEqual(self.run_cli(commit=COMMIT_A), 0)
        self.assertEqual(len(read_calls(self.log)), 1)
        self.assertTrue(slot.is_dir())
        self.assertTrue((slot / ".complete").is_file())
        self.assertTrue((slot / "lib/contracts/src/Pin.sol").is_file())
        entries = [p.name for p in self.cache_dir.iterdir()]
        self.assertFalse(any(name.startswith(".stale-") for name in entries), entries)
        self.assertFalse(any(name.startswith(".tmp-") for name in entries), entries)

    def test_concurrent_misses_serialize_and_install_once(self):
        slow_log = self.tmp / "slow-calls.jsonl"
        slow_wrapper = write_fake_forge_wrapper(self.tmp, slow_log, delay_seconds=0.35)
        slow_mise = f"{sys.executable} {slow_wrapper}"
        cache_dir = self.tmp / "shared-cache"
        proj_a = self.tmp / "proj-a"
        proj_b = self.tmp / "proj-b"
        proj_a.mkdir()
        proj_b.mkdir()

        results: list[tuple[Path, bool]] = []
        errors: list[BaseException] = []

        def worker(proj: Path):
            try:
                results.append(
                    FORGE_DEPS.ensure_cached(proj, cache_dir, COMMIT_A, BASE_DEPS, slow_mise.split(), self.repo_root)
                )
            except BaseException as exc:  # pragma: no cover - surfaced via assertion below
                errors.append(exc)

        t1 = threading.Thread(target=worker, args=(proj_a,))
        t2 = threading.Thread(target=worker, args=(proj_b,))
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)

        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertEqual(len(read_calls(slow_log)), 1)
        self.assertEqual(sorted(hit for _, hit in results), [False, True])

    def test_evict_and_promote_reuses_valid_winner(self):
        self.cache_dir.mkdir()
        key = FORGE_DEPS.compute_cache_key(COMMIT_A, BASE_DEPS)
        expected_dirs = FORGE_DEPS.expected_dep_dirs(BASE_DEPS)
        slot = self.cache_dir / key
        for name in expected_dirs:
            (slot / "lib" / name).mkdir(parents=True)
        (slot / "lib/contracts/winner.txt").write_text("winner", encoding="utf-8")
        digest = FORGE_DEPS.compute_tree_digest(slot / "lib")
        (slot / ".complete").write_text(
            json.dumps({"commit": COMMIT_A, "base_deps": list(BASE_DEPS), "tree_sha256": digest}) + "\n",
            encoding="utf-8",
        )

        loser_tmp = self.cache_dir / ".tmp-loser"
        (loser_tmp / "lib/contracts").mkdir(parents=True)
        (loser_tmp / "lib/contracts/loser.txt").write_text("loser", encoding="utf-8")

        promoted = FORGE_DEPS._evict_and_promote(
            loser_tmp, slot, self.cache_dir, expected_dirs, commit=COMMIT_A, base_deps=BASE_DEPS
        )
        self.assertFalse(promoted)
        self.assertFalse(loser_tmp.exists())
        self.assertTrue((slot / "lib/contracts/winner.txt").is_file())
        self.assertFalse((slot / "lib/contracts/loser.txt").exists())

    def test_mise_resolves_pinned_forge_from_repo_root_for_external_cache_dir(self):
        external_cache = self.tmp / "outside-repo-cache"
        fake_bin = self.tmp / "fake-bin"
        fake_bin.mkdir()
        forge_log = self.tmp / "resolved-forge-calls.jsonl"
        fake_forge = fake_bin / "forge"
        fake_forge.write_text(
            f"""#!{sys.executable}
import json, os, sys
from pathlib import Path
Path({str(forge_log)!r}).write_text(json.dumps({{"cwd": os.getcwd(), "args": sys.argv[1:]}}), encoding="utf-8")
for name in ("forge-std", "solady", "contracts"):
    (Path("lib") / name / "src").mkdir(parents=True, exist_ok=True)
    (Path("lib") / name / "src" / "Ok.sol").write_text("// ok\\n", encoding="utf-8")
""",
            encoding="utf-8",
        )
        fake_forge.chmod(0o755)

        mise_log = self.tmp / "mise-calls.json"
        fake_mise = fake_bin / "mise"
        fake_mise.write_text(
            f"""#!{sys.executable}
import json, sys
from pathlib import Path
Path({str(mise_log)!r}).write_text(json.dumps(sys.argv[1:]), encoding="utf-8")
assert sys.argv[1:4] == ["-C", {str(self.repo_root)!r}, "which"] and sys.argv[4] == "forge", sys.argv
print({str(fake_forge)!r})
""",
            encoding="utf-8",
        )
        fake_mise.chmod(0o755)

        rc = self.run_cli(
            commit=COMMIT_A,
            cache_dir=external_cache,
            mise_exec=f"{fake_mise} exec --",
        )
        self.assertEqual(rc, 0)
        self.assertEqual(
            json.loads(mise_log.read_text(encoding="utf-8")),
            ["-C", str(self.repo_root), "which", "forge"],
        )
        recorded = json.loads(forge_log.read_text(encoding="utf-8"))
        self.assertEqual(Path(recorded["cwd"]).parent.resolve(), external_cache.resolve())
        self.assertEqual(recorded["args"][:2], ["install", "--no-git"])
        self.assertTrue((self.project / "lib/contracts/src/Ok.sol").is_file())

    def test_keyboard_interrupt_during_install_cleans_temp_dir(self):
        with patch.object(FORGE_DEPS.subprocess, "Popen", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                FORGE_DEPS.ensure_cached(self.project, self.cache_dir, COMMIT_A, BASE_DEPS, (), self.repo_root)
        entries = [p.name for p in self.cache_dir.iterdir()]
        self.assertFalse(any(name.startswith(".tmp-") for name in entries), entries)

    def test_sigterm_during_install_cleans_temp_dir(self):
        ready_file = self.tmp / "install-ready.txt"
        slow_log = self.tmp / "sigterm-calls.jsonl"
        slow_wrapper = write_fake_forge_wrapper(self.tmp, slow_log, delay_seconds=30.0, ready_file=ready_file)
        with subprocess.Popen(
            [
                sys.executable,
                "-B",
                str(ROOT / "scripts/forge-deps.py"),
                "--repo-root",
                str(self.repo_root),
                "--project-dir",
                str(self.project),
                "--cache-dir",
                str(self.cache_dir),
                "--commit",
                COMMIT_A,
                "--mise-exec",
                f"{sys.executable} {slow_wrapper}",
                *BASE_DEPS,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ) as proc:
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline and not ready_file.is_file():
                self.assertIsNone(proc.poll())
                time.sleep(0.05)
            self.assertTrue(ready_file.is_file(), "forge stub never started")
            tmp_cwd = Path(ready_file.read_text(encoding="utf-8").strip())
            self.assertTrue(tmp_cwd.is_dir())

            proc.send_signal(signal.SIGTERM)
            proc.wait(timeout=10)
            self.assertNotEqual(proc.returncode, 0)
        self.assertFalse(tmp_cwd.exists())
        entries = [p.name for p in self.cache_dir.iterdir()]
        self.assertFalse(any(name.startswith(".tmp-") for name in entries), entries)

    def test_sigterm_terminates_child_process_group_and_cleans_temp_dir(self):
        ready_file = self.tmp / "pg-ready.txt"
        child_pid_file = self.tmp / "pg-child.pid"
        slow_log = self.tmp / "pg-calls.jsonl"
        slow_wrapper = write_fake_forge_wrapper(
            self.tmp,
            slow_log,
            delay_seconds=30.0,
            ready_file=ready_file,
            child_pid_file=child_pid_file,
        )
        with subprocess.Popen(
            [
                sys.executable,
                "-B",
                str(ROOT / "scripts/forge-deps.py"),
                "--repo-root",
                str(self.repo_root),
                "--project-dir",
                str(self.project),
                "--cache-dir",
                str(self.cache_dir),
                "--commit",
                COMMIT_A,
                "--mise-exec",
                f"{sys.executable} {slow_wrapper}",
                "--",
                *BASE_DEPS,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ) as proc:
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline and not (ready_file.is_file() and child_pid_file.is_file()):
                self.assertIsNone(proc.poll())
                time.sleep(0.05)
            self.assertTrue(child_pid_file.is_file(), "child subprocess never started")
            child_pid = int(child_pid_file.read_text(encoding="utf-8").strip())
            tmp_cwd = Path(ready_file.read_text(encoding="utf-8").strip())
            self.assertTrue(FORGE_DEPS._pid_alive(child_pid))

            proc.send_signal(signal.SIGTERM)
            proc.wait(timeout=10)
            self.assertEqual(proc.returncode, 143)

        # Wait briefly for kernel reaping of the terminated child process group.
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and FORGE_DEPS._pid_alive(child_pid):
            time.sleep(0.05)
        self.assertFalse(FORGE_DEPS._pid_alive(child_pid))
        self.assertFalse(tmp_cwd.exists())

    def test_sighup_terminates_child_process_group_and_cleans_temp_dir(self):
        if not hasattr(signal, "SIGHUP"):
            self.skipTest("SIGHUP unavailable on this platform")
        ready_file = self.tmp / "hup-ready.txt"
        child_pid_file = self.tmp / "hup-child.pid"
        slow_log = self.tmp / "hup-calls.jsonl"
        slow_wrapper = write_fake_forge_wrapper(
            self.tmp,
            slow_log,
            delay_seconds=30.0,
            ready_file=ready_file,
            child_pid_file=child_pid_file,
        )
        with subprocess.Popen(
            [
                sys.executable,
                "-B",
                str(ROOT / "scripts/forge-deps.py"),
                "--repo-root",
                str(self.repo_root),
                "--project-dir",
                str(self.project),
                "--cache-dir",
                str(self.cache_dir),
                "--commit",
                COMMIT_A,
                "--mise-exec",
                f"{sys.executable} {slow_wrapper}",
                "--",
                *BASE_DEPS,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ) as proc:
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline and not (ready_file.is_file() and child_pid_file.is_file()):
                self.assertIsNone(proc.poll())
                time.sleep(0.05)
            self.assertTrue(child_pid_file.is_file(), "child subprocess never started")
            child_pid = int(child_pid_file.read_text(encoding="utf-8").strip())
            tmp_cwd = Path(ready_file.read_text(encoding="utf-8").strip())
            self.assertTrue(FORGE_DEPS._pid_alive(child_pid))

            proc.send_signal(signal.SIGHUP)
            proc.wait(timeout=10)
            self.assertEqual(proc.returncode, 128 + signal.SIGHUP)

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and FORGE_DEPS._pid_alive(child_pid):
            time.sleep(0.05)
        self.assertFalse(FORGE_DEPS._pid_alive(child_pid))
        self.assertFalse(tmp_cwd.exists())

    def test_remove_path_does_not_recurse_unboundedly_when_chmod_fails(self):
        stuck_dir = self.tmp / "stuck"
        nested = stuck_dir / "locked"
        nested.mkdir(parents=True)
        (nested / "file.txt").write_text("x", encoding="utf-8")
        nested.chmod(0o000)
        try:
            if os.geteuid() == 0:
                self.skipTest("root bypasses chmod 000 checks")
            with patch.object(FORGE_DEPS.os, "chmod", side_effect=PermissionError("denied")):
                # ignore_errors=True must not raise RecursionError.
                FORGE_DEPS._remove_path(stuck_dir, ignore_errors=True)
                # ignore_errors=False must raise OSError, not RecursionError.
                with self.assertRaises(OSError):
                    FORGE_DEPS._remove_path(stuck_dir, ignore_errors=False)
        finally:
            nested.chmod(0o755)

    def test_tree_digest_detects_executable_bit_changes(self):
        self.assertEqual(self.run_cli(commit=COMMIT_A), 0)
        key = FORGE_DEPS.compute_cache_key(COMMIT_A, BASE_DEPS)
        slot = self.cache_dir / key
        pin = slot / "lib/contracts/src/Pin.sol"
        expected = FORGE_DEPS.expected_dep_dirs(BASE_DEPS)
        self.assertTrue(FORGE_DEPS.is_cache_valid(slot, expected, commit=COMMIT_A, base_deps=BASE_DEPS))

        pin.chmod(pin.stat().st_mode | stat.S_IXUSR)
        self.assertFalse(FORGE_DEPS.is_cache_valid(slot, expected, commit=COMMIT_A, base_deps=BASE_DEPS))
        self.assertEqual(self.run_cli(commit=COMMIT_A), 0)
        self.assertEqual(len(read_calls(self.log)), 2)

    def test_clean_cache_waits_for_active_reader_lock(self):
        self.assertEqual(self.run_cli(commit=COMMIT_A), 0)
        reader_entered = threading.Event()
        release_reader = threading.Event()
        clean_finished = threading.Event()
        errors: list[BaseException] = []

        def reader():
            try:
                with FORGE_DEPS._locked_cached_lib(
                    self.project, self.cache_dir, COMMIT_A, BASE_DEPS, self.mise_exec.split(), self.repo_root
                ) as (cached_lib, hit):
                    self.assertTrue(hit)
                    reader_entered.set()
                    release_reader.wait(timeout=5)
                    self.assertTrue((cached_lib / "contracts/src/Pin.sol").is_file())
            except BaseException as exc:  # pragma: no cover - surfaced via assertion below
                errors.append(exc)

        def cleaner():
            try:
                self.assertTrue(reader_entered.wait(timeout=5))
                FORGE_DEPS.clean_cache(str(self.cache_dir), self.repo_root)
                clean_finished.set()
            except BaseException as exc:  # pragma: no cover - surfaced via assertion below
                errors.append(exc)

        t_reader = threading.Thread(target=reader)
        t_cleaner = threading.Thread(target=cleaner)
        t_reader.start()
        t_cleaner.start()
        self.assertTrue(reader_entered.wait(timeout=5))
        time.sleep(0.15)
        self.assertFalse(clean_finished.is_set(), "clean_cache deleted cache while reader held LOCK_SH")
        release_reader.set()
        t_reader.join(timeout=10)
        t_cleaner.join(timeout=10)
        self.assertEqual(errors, [])
        self.assertTrue(clean_finished.is_set())
        self.assertFalse(self.cache_dir.exists())

    def test_install_uses_minimal_foundry_toml_and_strips_foundry_env(self):
        (self.project / "foundry.toml").write_text("[profile.default]\nlibs = ['custom-libs']\n", encoding="utf-8")
        with patch.dict(
            os.environ,
            {"FOUNDRY_CONFIG": "/nonexistent/foundry.toml", "FOUNDRY_LIBS": "other-libs"},
            clear=False,
        ):
            self.assertEqual(self.run_cli(commit=COMMIT_A), 0)
        calls = read_calls(self.log)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["foundry_toml"], FORGE_DEPS.MINIMAL_FOUNDRY_TOML)
        self.assertEqual(calls[0]["foundry_env"], [])

    def test_compute_tree_digest_fails_closed_on_unreadable_subdir_and_recovers(self):
        self.assertEqual(self.run_cli(commit=COMMIT_A), 0)
        key = FORGE_DEPS.compute_cache_key(COMMIT_A, BASE_DEPS)
        locked_dir = self.cache_dir / key / "lib/contracts/src"
        locked_dir.chmod(0o000)
        try:
            if os.geteuid() == 0:
                self.skipTest("root bypasses chmod 000 checks")
            with self.assertRaises(OSError):
                FORGE_DEPS.compute_tree_digest(self.cache_dir / key / "lib")
            self.assertFalse(
                FORGE_DEPS.is_cache_valid(
                    self.cache_dir / key,
                    FORGE_DEPS.expected_dep_dirs(BASE_DEPS),
                    commit=COMMIT_A,
                    base_deps=BASE_DEPS,
                )
            )
            # Recovery must succeed even with chmod 000 directory inside the corrupted slot.
            self.assertEqual(self.run_cli(commit=COMMIT_A), 0)
            self.assertEqual(len(read_calls(self.log)), 2)
            self.assertTrue((self.cache_dir / key / "lib/contracts/src/Pin.sol").is_file())
        finally:
            if locked_dir.exists():
                locked_dir.chmod(0o755)

    def test_is_cache_valid_rejects_symlinked_slot_or_marker(self):
        self.assertEqual(self.run_cli(commit=COMMIT_A), 0)
        key = FORGE_DEPS.compute_cache_key(COMMIT_A, BASE_DEPS)
        slot = self.cache_dir / key
        expected = FORGE_DEPS.expected_dep_dirs(BASE_DEPS)

        # Symlinked .complete marker must fail validation and recover.
        real_marker = self.tmp / "real-complete.json"
        shutil.move(str(slot / ".complete"), str(real_marker))
        os.symlink(str(real_marker), slot / ".complete")
        self.assertFalse(FORGE_DEPS.is_cache_valid(slot, expected, commit=COMMIT_A, base_deps=BASE_DEPS))
        self.assertEqual(self.run_cli(commit=COMMIT_A), 0)
        self.assertFalse((slot / ".complete").is_symlink())

        # Symlinked slot directory must fail validation and recover.
        moved_slot = self.tmp / "moved-slot"
        shutil.move(str(slot), str(moved_slot))
        os.symlink(str(moved_slot), slot)
        self.assertFalse(FORGE_DEPS.is_cache_valid(slot, expected, commit=COMMIT_A, base_deps=BASE_DEPS))
        self.assertEqual(self.run_cli(commit=COMMIT_A), 0)
        self.assertFalse(slot.is_symlink())
        self.assertTrue(slot.is_dir())

    def test_evict_and_promote_promotes_before_removing_stale_slot(self):
        self.cache_dir.mkdir()
        key = FORGE_DEPS.compute_cache_key(COMMIT_A, BASE_DEPS)
        expected = FORGE_DEPS.expected_dep_dirs(BASE_DEPS)
        slot = self.cache_dir / key
        (slot / "lib/contracts").mkdir(parents=True)
        (slot / "lib/contracts/old.txt").write_text("old", encoding="utf-8")

        new_tmp = self.cache_dir / ".tmp-new"
        for name in expected:
            (new_tmp / "lib" / name).mkdir(parents=True)
        (new_tmp / "lib/contracts/new.txt").write_text("new", encoding="utf-8")

        observed_slot_during_delete: list[bool] = []
        real_remove = FORGE_DEPS._remove_path

        def spy_remove(path: Path, **kwargs):
            if path.name.startswith(".stale-"):
                observed_slot_during_delete.append((slot / "lib/contracts/new.txt").is_file())
            real_remove(path, **kwargs)

        with patch.object(FORGE_DEPS, "_remove_path", side_effect=spy_remove):
            promoted = FORGE_DEPS._evict_and_promote(
                new_tmp, slot, self.cache_dir, expected, commit=COMMIT_A, base_deps=BASE_DEPS
            )
        self.assertTrue(promoted)
        self.assertEqual(observed_slot_during_delete, [True])

    def test_shared_lock_blocks_concurrent_eviction_during_copy(self):
        self.assertEqual(self.run_cli(commit=COMMIT_A), 0)
        key = FORGE_DEPS.compute_cache_key(COMMIT_A, BASE_DEPS)
        slot = self.cache_dir / key

        reader_entered = threading.Event()
        release_reader = threading.Event()
        writer_finished = threading.Event()
        errors: list[BaseException] = []

        def reader():
            try:
                with FORGE_DEPS._locked_cached_lib(
                    self.project, self.cache_dir, COMMIT_A, BASE_DEPS, self.mise_exec.split(), self.repo_root
                ) as (cached_lib, hit):
                    self.assertTrue(hit)
                    reader_entered.set()
                    release_reader.wait(timeout=5)
                    self.assertTrue((cached_lib / "contracts/src/Pin.sol").is_file())
            except BaseException as exc:  # pragma: no cover - surfaced via assertion below
                errors.append(exc)

        def writer():
            try:
                # Corrupt the slot after reader acquires LOCK_SH; writer must wait for LOCK_EX.
                self.assertTrue(reader_entered.wait(timeout=5))
                (slot / "lib/contracts/src/Pin.sol").write_text("// tampered\n", encoding="utf-8")
                FORGE_DEPS.ensure_cached(
                    self.project, self.cache_dir, COMMIT_A, BASE_DEPS, self.mise_exec.split(), self.repo_root
                )
                writer_finished.set()
            except BaseException as exc:  # pragma: no cover - surfaced via assertion below
                errors.append(exc)

        t_reader = threading.Thread(target=reader)
        t_writer = threading.Thread(target=writer)
        t_reader.start()
        t_writer.start()
        self.assertTrue(reader_entered.wait(timeout=5))
        time.sleep(0.15)
        self.assertFalse(writer_finished.is_set(), "writer evicted slot while reader held LOCK_SH")
        release_reader.set()
        t_reader.join(timeout=10)
        t_writer.join(timeout=10)
        self.assertEqual(errors, [])
        self.assertTrue(writer_finished.is_set())

    def test_concurrent_subprocesses_serialize_and_install_once(self):
        slow_log = self.tmp / "mp-calls.jsonl"
        slow_wrapper = write_fake_forge_wrapper(self.tmp, slow_log, delay_seconds=0.35)
        proj_a = self.tmp / "mp-proj-a"
        proj_b = self.tmp / "mp-proj-b"
        proj_a.mkdir()
        proj_b.mkdir()
        procs = [
            subprocess.Popen(
                [
                    sys.executable,
                    "-B",
                    str(ROOT / "scripts/forge-deps.py"),
                    "--repo-root",
                    str(self.repo_root),
                    "--project-dir",
                    str(proj),
                    "--cache-dir",
                    str(self.cache_dir),
                    "--commit",
                    COMMIT_A,
                    "--mise-exec",
                    f"{sys.executable} {slow_wrapper}",
                    "--",
                    *BASE_DEPS,
                ],
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            for proj in (proj_a, proj_b)
        ]
        outputs = [proc.communicate(timeout=15) for proc in procs]
        for proc, (out, err) in zip(procs, outputs):
            self.assertEqual(proc.returncode, 0, out + err)
        self.assertEqual(len(read_calls(slow_log)), 1)
        self.assertTrue((proj_a / "lib/contracts/src/Pin.sol").is_file())
        self.assertTrue((proj_b / "lib/contracts/src/Pin.sol").is_file())

    def test_copy_tree_preserves_permissions_and_cleans_readonly_fallback(self):
        self.assertEqual(self.run_cli(commit=COMMIT_A), 0)
        key = FORGE_DEPS.compute_cache_key(COMMIT_A, BASE_DEPS)
        cached_lib = self.cache_dir / key / "lib"
        exec_file = cached_lib / "contracts/src/helper.sh"
        exec_file.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
        exec_file.chmod(0o755)

        FORGE_DEPS.activate_lib(self.project, cached_lib)
        copied_mode = (self.project / "lib/contracts/src/helper.sh").stat().st_mode
        self.assertTrue(copied_mode & stat.S_IXUSR)

        # Simulate a failing cp that leaves behind a read-only file before copytree fallback.
        def failing_cp(cmd, **_kwargs):
            dst = Path(cmd[-1])
            (dst / "ro-dir").mkdir(parents=True)
            ro_file = dst / "ro-dir/file.txt"
            ro_file.write_text("partial", encoding="utf-8")
            ro_file.chmod(0o444)
            (dst / "ro-dir").chmod(0o555)
            return subprocess.CompletedProcess(cmd, 1)

        with patch.object(FORGE_DEPS.subprocess, "run", side_effect=failing_cp):
            FORGE_DEPS.activate_lib(self.project, cached_lib)
        self.assertTrue((self.project / "lib/contracts/src/helper.sh").is_file())
        self.assertFalse((self.project / "lib/ro-dir").exists())

    def test_clean_cache_rejects_unsafe_paths_and_non_cache_dirs(self):
        non_cache = self.tmp / "not-a-cache"
        non_cache.mkdir()
        (non_cache / "important.txt").write_text("keep", encoding="utf-8")

        symlink_cache = self.tmp / "symlink-cache"
        os.symlink(str(non_cache), symlink_cache)

        regular_file = self.tmp / "cache-file"
        regular_file.write_text("file", encoding="utf-8")

        for bad in (
            "",
            "   ",
            "/",
            "//",
            ".",
            "..",
            str(self.repo_root),
            str(self.repo_root.parent),
            str(Path.home()),
            str(tempfile.gettempdir()),
            str(symlink_cache),
            str(regular_file),
            str(non_cache),
        ):
            with self.subTest(cache_dir=bad):
                with self.assertRaises(ValueError):
                    FORGE_DEPS.clean_cache(bad, self.repo_root)

        self.assertTrue((non_cache / "important.txt").is_file())
        self.assertTrue(regular_file.is_file())
        self.assertFalse((non_cache / FORGE_DEPS.CACHE_LOCK_NAME).exists())

    def test_dead_pid_temp_dirs_are_swept_automatically(self):
        self.cache_dir.mkdir(parents=True)
        dead_tmp = self.cache_dir / ".tmp-999999-deadbeef"
        dead_tmp.mkdir()
        dead_copy = self.project / ".lib-copy-999999-deadbeef"
        dead_copy.mkdir()
        dead_no_cache_tmp = self.project / ".tmp-999999-deadbeef"
        dead_no_cache_tmp.mkdir()

        with patch.object(FORGE_DEPS, "_pid_alive", return_value=False):
            self.assertEqual(self.run_cli(commit=COMMIT_A), 0)

        self.assertFalse(dead_tmp.exists())
        self.assertFalse(dead_copy.exists())
        self.assertFalse(dead_no_cache_tmp.exists())

    def test_keyboard_interrupt_during_activate_cleans_temp_and_preserves_existing_lib(self):
        self.assertEqual(self.run_cli(commit=COMMIT_A), 0)
        cached_lib = self.cache_dir / FORGE_DEPS.compute_cache_key(COMMIT_A, BASE_DEPS) / "lib"
        sentinel = self.project / "lib/sentinel.txt"
        sentinel.write_text("keep-me\n", encoding="utf-8")

        def interrupted_copy(src: Path, dst: Path):
            dst.mkdir(parents=True)
            (dst / "partial").write_text("partial", encoding="utf-8")
            raise KeyboardInterrupt

        with patch.object(FORGE_DEPS, "_copy_tree_fast", side_effect=interrupted_copy):
            with self.assertRaises(KeyboardInterrupt):
                FORGE_DEPS.activate_lib(self.project, cached_lib)

        self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep-me\n")
        project_entries = [p.name for p in self.project.iterdir()]
        self.assertFalse(any(name.startswith((".lib-copy-", ".lib-old-")) for name in project_entries), project_entries)

    def test_activate_lib_replaces_existing_symlink_cleanly(self):
        self.assertEqual(self.run_cli(commit=COMMIT_A), 0)
        key = FORGE_DEPS.compute_cache_key(COMMIT_A, BASE_DEPS)
        cached_lib = self.cache_dir / key / "lib"
        shutil.rmtree(self.project / "lib")
        os.symlink(str(cached_lib), self.project / "lib")
        self.assertTrue((self.project / "lib").is_symlink())

        FORGE_DEPS.activate_lib(self.project, cached_lib)
        self.assertFalse((self.project / "lib").is_symlink())
        self.assertTrue((self.project / "lib/contracts/src/Pin.sol").is_file())

    def test_rejects_invalid_and_mutable_commits(self):
        for bad in (
            "",
            "main",
            "HEAD",
            "v8.3.0",
            "385f21a4",
            "z" * 40,
            "../escape",
            "a/b",
            "-flag",
            "abc def",
            ".hidden",
            "foo..bar",
        ):
            with self.subTest(commit=bad):
                with self.assertRaises(ValueError):
                    FORGE_DEPS.validate_commit(bad)


class MakeAndRealForgeIntegrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        copy_ops_fixture(self.repo)
        self.project = self.repo / "active/evm"
        self.log = self.tmp / "calls.jsonl"
        self.wrapper = write_fake_forge_wrapper(self.tmp, self.log)

    def run_make(self, *args, cwd=None):
        env = dict(os.environ)
        env.pop("FORGE_DEPS_CACHE_DIR", None)
        env.pop("FORGE_DEPS_NO_CACHE", None)
        env.setdefault("GOPATH", str(self.tmp / "gopath"))
        return subprocess.run(
            ["make", *args],
            cwd=cwd or self.repo,
            env=env,
            text=True,
            capture_output=True,
        )

    def test_clean_lib_preserves_deps_cache_and_clean_deps_cache_wipes_it(self):
        base_args = [
            f"PROJECT_DIR={self.project}",
            f"BASE_CONTRACTS_COMMIT={COMMIT_A}",
            f"MISE_EXEC={sys.executable} {self.wrapper}",
        ]
        res1 = self.run_make("forge-deps", *base_args)
        self.assertEqual(res1.returncode, 0, res1.stdout + res1.stderr)
        self.assertTrue((self.project / "lib").is_dir())
        self.assertFalse((self.project / "lib").is_symlink())
        self.assertTrue((self.repo / ".deps").is_dir())
        self.assertFalse((self.project / ".deps").exists())
        self.assertEqual(len(read_calls(self.log)), 1)

        # clean-lib removes lib/ but keeps repo-root .deps/ intact.
        res_clean = self.run_make("clean-lib", f"PROJECT_DIR={self.project}")
        self.assertEqual(res_clean.returncode, 0, res_clean.stdout + res_clean.stderr)
        self.assertFalse(os.path.lexists(self.project / "lib"))
        self.assertTrue((self.repo / ".deps").is_dir())

        # Re-running forge-deps hits the preserved cache without re-running forge install.
        res2 = self.run_make("forge-deps", *base_args)
        self.assertEqual(res2.returncode, 0, res2.stdout + res2.stderr)
        self.assertEqual(len(read_calls(self.log)), 1)
        self.assertTrue((self.project / "lib").is_dir())
        self.assertFalse((self.project / "lib").is_symlink())

        # clean-deps-cache wipes .deps/.
        res_wipe = self.run_make("clean-deps-cache")
        self.assertEqual(res_wipe.returncode, 0, res_wipe.stdout + res_wipe.stderr)
        self.assertFalse((self.repo / ".deps").exists())

    def test_failed_forge_deps_preserves_existing_lib(self):
        base_args = [
            f"PROJECT_DIR={self.project}",
            f"BASE_CONTRACTS_COMMIT={COMMIT_A}",
            f"MISE_EXEC={sys.executable} {self.wrapper}",
        ]
        self.assertEqual(self.run_make("forge-deps", *base_args).returncode, 0)
        sentinel = self.project / "lib/sentinel.txt"
        sentinel.write_text("existing-lib\n", encoding="utf-8")

        # Invalid commit must fail without wiping existing lib/.
        bad = self.run_make(
            "forge-deps",
            f"PROJECT_DIR={self.project}",
            "BASE_CONTRACTS_COMMIT=main",
            f"MISE_EXEC={sys.executable} {self.wrapper}",
        )
        self.assertNotEqual(bad.returncode, 0)
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "existing-lib\n")

    def test_make_forge_deps_honors_no_cache_flag(self):
        res = self.run_make(
            "forge-deps",
            "FORGE_DEPS_NO_CACHE=1",
            f"PROJECT_DIR={self.project}",
            f"BASE_CONTRACTS_COMMIT={COMMIT_A}",
            f"MISE_EXEC={sys.executable} {self.wrapper}",
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertFalse((self.repo / ".deps").exists())
        self.assertTrue((self.project / "lib/contracts/src/Pin.sol").is_file())

    def test_make_forge_deps_falsy_no_cache_values_use_cache_and_empty_commit_fails(self):
        for falsy in ("0", "false", "FALSE", "no", "off"):
            with self.subTest(no_cache=falsy):
                res = self.run_make(
                    "forge-deps",
                    f"FORGE_DEPS_NO_CACHE={falsy}",
                    f"PROJECT_DIR={self.project}",
                    f"BASE_CONTRACTS_COMMIT={COMMIT_A}",
                    f"MISE_EXEC={sys.executable} {self.wrapper}",
                )
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue((self.repo / ".deps").is_dir())
        self.assertEqual(len(read_calls(self.log)), 1)

        empty = self.run_make(
            "forge-deps",
            f"PROJECT_DIR={self.project}",
            "BASE_CONTRACTS_COMMIT=",
            f"MISE_EXEC={sys.executable} {self.wrapper}",
        )
        self.assertNotEqual(empty.returncode, 0)
        self.assertIn("BASE_CONTRACTS_COMMIT must be set in .env", empty.stderr)

        spaced = self.run_make(
            "forge-deps",
            f"PROJECT_DIR={self.project}",
            f"BASE_CONTRACTS_COMMIT={COMMIT_A}   ",
            f"MISE_EXEC={sys.executable} {self.wrapper}",
        )
        self.assertEqual(spaced.returncode, 0, spaced.stdout + spaced.stderr)
        self.assertEqual(len(read_calls(self.log)), 1)

    def test_make_clean_deps_cache_refuses_unsafe_targets(self):
        non_cache = self.tmp / "non-cache-dir"
        non_cache.mkdir()
        (non_cache / "keep.txt").write_text("keep\n", encoding="utf-8")

        for unsafe in ("", "/", ".", "..", str(self.repo), str(non_cache)):
            with self.subTest(unsafe=unsafe):
                res = self.run_make("clean-deps-cache", f"FORGE_DEPS_CACHE_DIR={unsafe}")
                self.assertNotEqual(res.returncode, 0, f"expected refusal for {unsafe!r}")
                self.assertIn("Refusing to clean", res.stderr)
        self.assertTrue((non_cache / "keep.txt").is_file())
        self.assertTrue((self.repo / "Makefile").is_file())

    def test_make_deps_isolates_cache_for_task_deps_and_legacy_deps_hooks(self):
        for name, hook in (
            ("task-deps-hook", "task-deps: patch-lib\n"),
            ("legacy-deps-hook", "deps: patch-lib\n"),
        ):
            with self.subTest(name=name):
                task_dir = self.repo / "active/evm/tasks" / name
                task_dir.mkdir(parents=True)
                (task_dir / "Makefile").write_text(
                    "include ../../../../Makefile\n"
                    "PROJECT_DIR := $(abspath ../..)\n"
                    f"BASE_CONTRACTS_COMMIT := {COMMIT_A}\n"
                    "bootstrap-mise install-eip712sign: ; @true\n"
                    ".PHONY: patch-lib\n"
                    f"{hook}"
                    "patch-lib:\n"
                    f"\t@echo '// patched by {name}' >> $(PROJECT_DIR)/lib/contracts/src/Pin.sol\n",
                    encoding="utf-8",
                )
                res = self.run_make("deps", f"MISE_EXEC={sys.executable} {self.wrapper}", cwd=task_dir)
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

                lib = self.project / "lib"
                self.assertFalse(lib.is_symlink())
                self.assertIn(f"// patched by {name}", (lib / "contracts/src/Pin.sol").read_text(encoding="utf-8"))
                slots = [p for p in (self.repo / ".deps").iterdir() if p.is_dir()]
                self.assertEqual(len(slots), 1)
                self.assertNotIn(
                    f"// patched by {name}",
                    (slots[0] / "lib/contracts/src/Pin.sol").read_text(encoding="utf-8"),
                )

    def test_real_forge_build_with_cached_deps(self):
        forge = resolve_pinned_forge()
        if forge is None:
            self.skipTest("pinned forge not available via mise")

        res = self.run_make(
            "forge-deps",
            f"PROJECT_DIR={self.project}",
            f"BASE_CONTRACTS_COMMIT={COMMIT_A}",
            f"MISE_EXEC={sys.executable} {self.wrapper}",
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue((self.project / "lib").is_dir())
        self.assertFalse((self.project / "lib").is_symlink())

        (self.project / "script").mkdir(parents=True, exist_ok=True)
        (self.project / "script/UsePin.s.sol").write_text(
            "// SPDX-License-Identifier: MIT\n"
            "pragma solidity 0.8.15;\n"
            "import {Pin} from \"src/Pin.sol\";\n"
            "import {Std} from \"forge-std/Std.sol\";\n"
            "contract UsePin {\n"
            "    function id() external pure returns (uint256) { return Pin.ID; }\n"
            "}\n",
            encoding="utf-8",
        )
        build = subprocess.run([forge, "build"], cwd=self.project, text=True, capture_output=True)
        self.assertEqual(build.returncode, 0, build.stdout + build.stderr)


if __name__ == "__main__":
    unittest.main()
