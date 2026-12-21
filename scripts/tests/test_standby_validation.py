from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

from scripts.tests.test_standby_lifecycle import ROOT, StandbyFixture, copy_canonical_task, run


class FixtureRPC(BaseHTTPRequestHandler):
    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        response = {"jsonrpc": "2.0", "id": request["id"]}
        if request["method"] == "eth_chainId":
            response["result"] = "0x7a69"
        else:
            response["error"] = {"code": -32601, "message": "fixture supports chain ID only"}
        encoded = json.dumps(response).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(encoded)

    def log_message(self, *args):
        pass


class StandbyValidation(StandbyFixture):
    def setUp(self):
        super().setUp()
        signer = Path(os.environ["STANDBY_SIGNER_HOME"])
        rpc = ThreadingHTTPServer(("127.0.0.1", 0), FixtureRPC)
        self.addCleanup(rpc.server_close)
        self.addCleanup(rpc.shutdown)
        threading.Thread(target=rpc.serve_forever, daemon=True).start()
        network_env = self.repo / "config/local.env"
        network_env.write_text(network_env.read_text().replace("127.0.0.1:1", f"127.0.0.1:{rpc.server_port}"))
        bin_dir = self.repo / "bin"
        bin_dir.mkdir()
        for tool in ("mise", "ottr-cli"):
            stub = bin_dir / tool
            stub.write_text(f'#!/bin/sh\nexec python3 "$SOURCE_ROOT/scripts/tests/credential-stubs.py" {tool} "$@"\n')
            stub.chmod(0o755)
        node = run("mise", "-C", str(ROOT), "which", "node", cwd=ROOT)
        self.assertEqual(node.returncode, 0, node.stderr)
        self.env.update(
            PATH=f"{bin_dir}:{os.environ['PATH']}", ORIGINAL_PATH=os.environ["PATH"],
            ORIGINAL_HOME=os.environ["HOME"], HOME=str(self.repo / "home"), SOURCE_ROOT=str(ROOT),
            PINNED_NODE=node.stdout.strip(), STANDBY_SIGNER_HOME=str(signer),
            SIGNER_SMOKE_MARKER=str(self.repo / "opened"),
        )
        (self.repo / "signer-tool").mkdir()
        (self.repo / "active/evm/tasks").mkdir(parents=True, exist_ok=True)
        overrides = self.repo / "offline.mk"
        overrides.write_text(".PHONY: bootstrap-mise checkout-signer-tool deps-signer-tool\nbootstrap-mise checkout-signer-tool deps-signer-tool: ; @true\n")
        self.options = ("-f", "Makefile", "-f", str(overrides))

    def test_pinned_generator_and_signer_entry(self):
        options = self.options
        before = self.snapshot()
        result = self.make("prepare", "local", *options)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.snapshot(), before)
        result = self.make("gen-validation-cb", "local", *options)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        validation = json.loads((self.config / "validations/base-signer.json").read_text())
        call = json.loads((self.config / "validations/.call-fixture.json").read_text())
        expected = run("mise", "-C", str(ROOT), "exec", "--", "cast", "calldata", "delayTimestamp(uint256,uint64)", "0", "20000", cwd=ROOT)
        self.assertEqual(expected.returncode, 0, expected.stderr)
        self.assertEqual(call["calldata"], expected.stdout.strip())
        self.assertEqual(call["target"].lower(), "0x0000000000000000000000000000000000001234")
        self.assertEqual((call["count"], call["operation"], call["value"]), (1, 0, 0))
        responder = "0x000000000000000000000000000000000000beef"
        self.assertEqual(call["safe"].lower(), responder)
        self.assertEqual(validation["expectedDomainAndMessageHashes"]["address"].lower(), responder)
        self.assertEqual([entry["address"].lower() for entry in validation["stateOverrides"]], [responder])
        self.assertTrue(any(entry["address"].lower() == call["target"] for entry in validation["stateChanges"]))
        self.assertTrue(validation["skipTaskOriginValidation"])
        tokens = shlex.split(validation["cmd"])
        self.assertEqual(tokens[tokens.index("--sig") + 1:tokens.index("--sig") + 3], ["sign(address[])", "[]"])
        self.assertIn("UPGRADE_ID=0", tokens)
        self.assertNotIn("SECURITY_COUNCIL", validation["cmd"])
        self.assertNotIn("RECORD_STATE_DIFF", (self.config / ".env").read_text())
        result = self.make("sign-task", "local", *options)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.repo / "opened").read_text(), "opened")

    def test_sign_task_aborts_when_npm_ci_fails(self):
        self.env["SIGNER_FAIL_NPM_CI"] = "1"
        result = self.make("sign-task", "local", *self.options)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.repo / "opened").exists())

    def test_sign_task_aborts_when_npm_build_fails(self):
        self.env["SIGNER_FAIL_NPM_BUILD"] = "1"
        result = self.make("sign-task", "local", *self.options)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.repo / "opened").exists())

    def test_verifier_deployment_and_both_nested_validations(self):
        self.task = self.repo / "standby/evm/tasks/update-verifier-hashes"
        copy_canonical_task(ROOT / "standby/evm/tasks/update-verifier-hashes", self.task)
        self.config = self.task / "config/local"
        self.config.mkdir(parents=True)
        (self.config / ".env").write_text(
            "BASE_CONTRACTS_COMMIT=8c21f6d08a36b4059ae2bb8938f1e7e758a0e962\nGAME_TYPE=42\n"
            "CURRENT_AGGREGATE_VERIFIER=0x0000000000000000000000000000000000001111\n"
            + "".join(f"AGGREGATE_VERIFIER_{key}_HASH=0x{value:064x}\n" for key, value in (("TEE_IMAGE", 4), ("ZK_RANGE", 5), ("ZK_AGGREGATE", 6)))
        )
        (self.config / "README.md").write_text("Status: READY TO SIGN\n\n# Fixture verifier rotation\n")
        (self.config / "addresses.json").write_text('{"aggregateVerifier":"0x0000000000000000000000000000000000002222"}\n')
        network_env = self.repo / "config/local.env"
        network_env.write_text(network_env.read_text() + "DISPUTE_GAME_FACTORY_PROXY=0x0000000000000000000000000000000000001234\nPROXY_ADMIN_OWNER=0x000000000000000000000000000000000000beef\nCB_MULTISIG=0x000000000000000000000000000000000000cafe\nBASE_SECURITY_COUNCIL=0x000000000000000000000000000000000000face\n")
        canonical = {name: data for name, data in self.snapshot().items() if not name.startswith("config/")}
        result = self.make("prepare", "local", *self.options)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        domains = set()
        for target, filename, inner in (("gen-validation-cb", "base-signer.json", "cafe"), ("gen-validation-sc", "security-council-signer.json", "face")):
            with self.subTest(target=target):
                replacement = json.loads((self.config / "addresses.json").read_text())["aggregateVerifier"]
                result = self.make(target, "local", *self.options)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                validation = json.loads((self.config / "validations" / filename).read_text())
                call = json.loads((self.config / "validations/.call-fixture.json").read_text())
                expected = run("mise", "-C", str(ROOT), "exec", "--", "cast", "calldata", "setImplementation(uint32,address)", "42", replacement, cwd=ROOT)
                self.assertEqual(expected.returncode, 0, expected.stderr)
                self.assertEqual(call["calldata"], expected.stdout.strip())
                safe = "0x" + inner.rjust(40, "0")
                self.assertEqual(call["target"].lower(), "0x0000000000000000000000000000000000001234")
                self.assertEqual((call["count"], call["operation"], call["value"]), (1, 0, 0))
                self.assertEqual(call["safe"].lower(), safe)
                self.assertEqual(validation["expectedDomainAndMessageHashes"]["address"].lower(), "0x000000000000000000000000000000000000beef")
                domains.add(validation["expectedDomainAndMessageHashes"]["domainHash"])
                self.assertEqual({entry["address"].lower() for entry in validation["stateOverrides"]}, {safe, "0x000000000000000000000000000000000000beef"})
                self.assertTrue(any(entry["address"].lower() == call["target"].lower() for entry in validation["stateChanges"]))
                self.assertTrue(validation["skipTaskOriginValidation"])
                self.assertIn(safe, validation["cmd"].lower())
                self.assertIn("BASE_CONTRACTS_COMMIT=8c21f6d08a36b4059ae2bb8938f1e7e758a0e962", validation["cmd"])
                tokens = shlex.split(validation["cmd"])
                self.assertFalse(any(Path(token.split("=", 1)[-1]).is_absolute() for token in tokens))
                self.assertNotIn("PRESTATE_JSON", validation["cmd"])
                self.assertNotIn("FOUNDRY_CONFIG", validation["cmd"])
        self.assertEqual(len(domains), 2)
        deployed = json.loads((self.config / "addresses.json").read_text())
        self.assertNotEqual(int(deployed["aggregateVerifier"], 16), 0)
        self.assertGreater(len(deployed["aggregateVerifierConstructorArgs"]), 2)
        self.assertEqual({name: data for name, data in self.snapshot().items() if not name.startswith("config/")}, canonical)
        self.assertFalse((self.repo / "active/evm/records").exists())

    def test_release_directory_register_and_disable_validations(self):
        incident_safe = "0x14536667Cd30e52C0b458BaACcB9faDA7046E056"
        portal = "0x0000000000000000000000000000000000001234"
        directory = "0x0000000000000000000000000000000000003333"
        target = "0x0000000000000000000000000000000000004444"
        runtime_code_hash = "0xc1d5b4ce3e2a6227293fccce2904121c8647bbe16c1216340b851bf12d12560e"
        activation_time = "1800176400"
        l2_chain_id = "8453"
        network_env = self.repo / "config/local.env"
        l1_rpc = next(line.split("=", 1)[1] for line in network_env.read_text().splitlines() if line.startswith("L1_RPC_URL="))
        network_env.write_text(
            network_env.read_text()
            + f"L2_RPC_URL={l1_rpc}\nL2_CHAIN_ID={l2_chain_id}\n"
            + f"export INCIDENT_MULTISIG={incident_safe}\nexport OPTIMISM_PORTAL={portal}\n"
        )
        cases = (
            (
                "release-directory-register",
                (
                    "BASE_CONTRACTS_COMMIT=385f21a41f277d287db92fffe88dca41299162ea\n"
                    f"RELEASE_DIRECTORY={directory}\n"
                    f"RELEASE_TARGET={target}\n"
                    f"RELEASE_RUNTIME_CODE_HASH={runtime_code_hash}\n"
                    f"ACTIVATION_TIME={activation_time}\n"
                ),
                250000,
                ("register((uint256,address,bytes32,uint64,bool))", f"({l2_chain_id},{target},{runtime_code_hash},{activation_time},true)"),
            ),
            (
                "release-directory-disable",
                (
                    "BASE_CONTRACTS_COMMIT=385f21a41f277d287db92fffe88dca41299162ea\n"
                    f"RELEASE_DIRECTORY={directory}\n"
                    f"RELEASE_TARGET={target}\n"
                ),
                150000,
                ("disable(address)", target),
            ),
        )
        for op, env_text, gas_limit, inner_args in cases:
            with self.subTest(op=op):
                self.task = self.repo / "standby/evm/tasks" / op
                copy_canonical_task(ROOT / "standby/evm/tasks" / op, self.task)
                self.config = self.task / "config/local"
                self.config.mkdir(parents=True)
                (self.config / ".env").write_text(env_text)
                (self.config / "README.md").write_text(f"# Fixture {op}\n\nStatus: READY TO SIGN\n")
                canonical = {name: data for name, data in self.snapshot().items() if not name.startswith("config/")}
                result = self.make("prepare", "local", *self.options)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                result = self.make("gen-validation-cb", "local", *self.options)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                validation = json.loads((self.config / "validations/base-signer.json").read_text())
                call = json.loads((self.config / "validations/.call-fixture.json").read_text())
                inner_calldata = run("mise", "-C", str(ROOT), "exec", "--", "cast", "calldata", *inner_args, cwd=ROOT)
                self.assertEqual(inner_calldata.returncode, 0, inner_calldata.stderr)
                expected = run(
                    "mise", "-C", str(ROOT), "exec", "--", "cast", "calldata",
                    "depositTransaction(address,uint256,uint64,bool,bytes)",
                    directory, "0", str(gas_limit), "false", inner_calldata.stdout.strip(), cwd=ROOT,
                )
                self.assertEqual(expected.returncode, 0, expected.stderr)
                self.assertEqual(call["calldata"], expected.stdout.strip())
                self.assertEqual(call["target"].lower(), portal.lower())
                self.assertEqual((call["count"], call["operation"], call["value"]), (1, 0, 0))
                self.assertEqual(call["safe"].lower(), incident_safe.lower())
                self.assertEqual(validation["expectedDomainAndMessageHashes"]["address"].lower(), incident_safe.lower())
                self.assertEqual([entry["address"].lower() for entry in validation["stateOverrides"]], [incident_safe.lower()])
                self.assertTrue(any(entry["address"].lower() == portal.lower() for entry in validation["stateChanges"]))
                self.assertTrue(validation["skipTaskOriginValidation"])
                self.assertIn("taskInputs", validation)
                tokens = shlex.split(validation["cmd"])
                self.assertEqual(tokens[tokens.index("--sig") + 1:tokens.index("--sig") + 3], ["sign(address[])", "[]"])
                self.assertIn(f"RELEASE_DIRECTORY={directory}", tokens)
                self.assertIn(f"RELEASE_TARGET={target}", tokens)
                self.assertNotIn("run-release-directory-forge", validation["cmd"])
                self.assertNotIn("FOUNDRY_CONFIG", validation["cmd"])
                self.assertFalse(any(Path(token.split("=", 1)[-1]).is_absolute() for token in tokens))
                result = self.make("sign-task", "local", *self.options)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual((self.repo / "opened").read_text(), "opened")
                self.assertEqual({name: data for name, data in self.snapshot().items() if not name.startswith("config/")}, canonical)
                self.assertFalse((self.repo / "active/evm/records").exists())


_LOOPBACK_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _http_request(url, method="GET", headers=None, payload=None, timeout=15):
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with _LOOPBACK_OPENER.open(req, timeout=timeout) as response:
            return response.status, response.headers, response.read().decode()
    except urllib.error.HTTPError as error:
        with error:
            return error.code, error.headers, error.read().decode()


def _next_script_args(signer, script_name):
    package = json.loads((signer / "package.json").read_text())
    tokens = shlex.split(package["scripts"][script_name])
    env_overrides = {}
    index = 0
    while index < len(tokens) and "=" in tokens[index]:
        key, value = tokens[index].split("=", 1)
        env_overrides[key] = value
        index += 1
    if index >= len(tokens) or tokens[index] != "next":
        raise ValueError(f"unexpected signer {script_name} script: {package['scripts'][script_name]}")
    return env_overrides, tokens[index + 1:]


class SignerServerContract(unittest.TestCase):
    """Black-box HTTP contract tests against the pinned task-signing-tool production server."""

    @classmethod
    def setUpClass(cls):
        signer = Path(os.environ["STANDBY_SIGNER_HOME"]).resolve()
        node = run("mise", "-C", str(ROOT), "which", "node", cwd=ROOT)
        if node.returncode != 0:
            raise RuntimeError(f"failed to locate node via mise: {node.stderr}")
        node_bin = Path(node.stdout.strip())
        next_cache = signer / ".next"
        if not (next_cache / "BUILD_ID").is_file():
            had_next_cache = next_cache.exists()
            npm = run("mise", "-C", str(ROOT), "which", "npm", cwd=ROOT)
            if npm.returncode != 0:
                raise RuntimeError(f"failed to locate npm via mise: {npm.stderr}")
            build_env = dict(os.environ, PATH=f"{node_bin.parent}:{os.environ['PATH']}")
            build = run(npm.stdout.strip(), "run", "build", cwd=signer, env=build_env)
            if build.returncode != 0:
                raise RuntimeError(f"signer production build failed:\n{build.stdout}\n{build.stderr}")
            if not had_next_cache:
                cls.addClassCleanup(shutil.rmtree, next_cache, ignore_errors=True)

        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.repo = Path(temp.name).resolve()
        (cls.repo / "active/evm/tasks").mkdir(parents=True)
        if (ROOT / "active/evm/script").is_dir():
            shutil.copytree(ROOT / "active/evm/script", cls.repo / "active/evm/script", symlinks=True)
        canonical_ops = sorted(p.name for p in (ROOT / "standby/evm/tasks").iterdir() if p.is_dir())
        if not canonical_ops:
            raise RuntimeError("expected at least one canonical standby operation")
        for op in canonical_ops:
            copy_canonical_task(ROOT / "standby/evm/tasks" / op, cls.repo / "standby/evm/tasks" / op)

        cls.marker = cls.repo / ".forge-marker"
        cls.base_url = cls._start_signer_server(signer, node_bin)

    @classmethod
    def _start_signer_server(cls, signer, node_bin):
        start_env, next_args = _next_script_args(signer, "start")
        signer_cwd = cls.repo / "signer-tool"
        signer_cwd.mkdir()
        stub_bin = cls.repo / ".stub-bin"
        stub_bin.mkdir(exist_ok=True)
        stub_script = (
            '#!/bin/sh\n'
            'printf "%s\\n%s\\n%s" "${RECORD_STATE_DIFF:-}" "$(pwd)" "$*" > "$CONTRACT_FORGE_MARKER"\n'
            'exit 73\n'
        )
        for tool in ("mise", "forge"):
            stub = stub_bin / tool
            stub.write_text(stub_script)
            stub.chmod(0o755)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        log_path = cls.repo / ".signer-start.log"
        env = dict(
            os.environ,
            **start_env,
            PATH=f"{stub_bin}:{node_bin.parent}:{os.environ['PATH']}",
            CONTRACT_FORGE_MARKER=str(cls.marker),
        )
        next_bin = signer / "node_modules/.bin/next"
        with open(log_path, "w") as log_file:
            proc = subprocess.Popen(
                [str(node_bin), str(next_bin), *next_args, "-p", str(port), str(signer)],
                cwd=signer_cwd, env=env, stdout=log_file, stderr=subprocess.STDOUT, start_new_session=True,
            )

        def stop_server():
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            if proc.poll() is None:
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    proc.wait(timeout=5)
            # Reap any grandchildren (e.g. next-server) before temp dir cleanup.
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

        cls.addClassCleanup(stop_server)
        base_url = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 30
        last_error = None
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(f"signer server exited early ({proc.returncode}):\n{log_path.read_text()}")
            try:
                status, _, _ = _http_request(f"{base_url}/api/upgrades?readyToSign=true", timeout=5)
                if status == 200:
                    return base_url
            except OSError as error:
                last_error = error
            time.sleep(0.25)
        raise RuntimeError(f"signer server did not become ready ({last_error}):\n{log_path.read_text()}")

    def _assert_stub_marker(self, expected_cmd_fragment=None):
        lines = self.marker.read_text().splitlines()
        self.assertEqual(len(lines), 3, lines)
        self.assertEqual(lines[0], "true")
        self.assertEqual(Path(lines[1]).resolve(), self.repo / "active/evm")
        self.assertIn("forge script", lines[2])
        if expected_cmd_fragment:
            self.assertIn(expected_cmd_fragment, lines[2])

    def _assert_simulation_reached_stub(self, task_id, network, user_type, expected_cmd_fragment=None):
        self.marker.unlink(missing_ok=True)
        status, _, body = _http_request(
            f"{self.base_url}/api/validate", method="POST",
            headers={"Content-Type": "application/json", "Origin": self.base_url},
            payload={"upgradeId": task_id, "network": network, "userType": user_type},
        )
        self.assertEqual(status, 500, body)
        self.assertIn("forge command failed with exit code 73", body)
        self._assert_stub_marker(expected_cmd_fragment=expected_cmd_fragment)

    def _assert_task_origin_blocked_simulation(self, body):
        origin_result = json.loads(body)
        self.assertTrue(origin_result["success"], body)
        task_origin = origin_result["data"]["taskOriginValidation"]
        self.assertTrue(task_origin["enabled"], body)
        results = task_origin["results"]
        self.assertEqual(
            {entry["role"] for entry in results},
            {"taskCreator", "baseFacilitator", "securityCouncilFacilitator"},
        )
        failed = [entry for entry in results if not entry["success"]]
        self.assertGreater(len(failed), 0, body)
        tarball_errors = ("Symbolic links are not allowed", "Task folder path", "Unsupported file entry")
        for entry in failed:
            error = entry.get("error", "")
            self.assertFalse(any(token in error for token in tarball_errors), f"unexpected tarball failure: {entry}")
        self.assertFalse(self.marker.exists())

    def _assert_profile_validates(self, tree, task_id, network, profile_name, profile_data, expected_cmd_fragment=None):
        if profile_data.get("skipTaskOriginValidation") is True:
            self._assert_simulation_reached_stub(task_id, network, profile_name, expected_cmd_fragment)
            return
        # A task-origin-enabled profile either verifies all signatures and reaches the
        # forge stub (500 + exit 73 + marker) or stops at task-origin failure (200).
        # Any other 500 (such as missing taskOriginConfig) must fail.
        self.marker.unlink(missing_ok=True)
        status, _, body = _http_request(
            f"{self.base_url}/api/validate", method="POST",
            headers={"Content-Type": "application/json", "Origin": self.base_url},
            payload={"upgradeId": task_id, "network": network, "userType": profile_name},
        )
        if status == 500:
            self.assertIn("forge command failed with exit code 73", body)
            self._assert_stub_marker(expected_cmd_fragment=expected_cmd_fragment)
            return
        self.assertEqual(status, 200, f"{tree}/{task_id}/{network}/{profile_name}: {status} {body}")
        self._assert_task_origin_blocked_simulation(body)
        probe_name = f"{profile_name}-contract-check"
        probe_path = self.repo / tree / "evm/tasks" / task_id / "config" / network / "validations" / f"{probe_name}.json"
        probe_path.write_text(json.dumps({**profile_data, "skipTaskOriginValidation": True}))
        try:
            self._assert_simulation_reached_stub(task_id, network, probe_name, expected_cmd_fragment)
        finally:
            probe_path.unlink(missing_ok=True)

    def test_security_headers_and_loopback_guards(self):
        status, headers, _ = _http_request(f"{self.base_url}/", timeout=20)
        self.assertEqual(status, 200)
        csp = headers.get("Content-Security-Policy", "")
        self.assertIn("default-src 'self'", csp)
        self.assertIn("script-src 'self' 'nonce-", csp)
        self.assertIn("style-src 'self'", csp)
        self.assertIn("connect-src 'self'", csp)
        self.assertNotIn("'unsafe-eval'", csp)
        self.assertNotIn("'unsafe-inline'", csp)
        self.assertEqual(headers.get("X-Frame-Options"), "DENY")
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(headers.get("Referrer-Policy"), "no-referrer")
        self.assertEqual(headers.get("Cross-Origin-Resource-Policy"), "same-origin")
        self.assertEqual(headers.get("Cross-Origin-Opener-Policy"), "same-origin")
        self.assertIsNone(headers.get("X-Powered-By"))

        status, _, _ = _http_request(f"{self.base_url}/api/upgrades?readyToSign=true", headers={"Host": "evil.example:3000"})
        self.assertEqual(status, 403)
        for endpoint, payload in (
            ("/api/validate", {"upgradeId": "delay-upgrade-activation", "network": "mainnet", "userType": "base-signer"}),
            ("/api/install-deps", {"upgradeId": "delay-upgrade-activation", "network": "mainnet"}),
            ("/api/sign", {}),
        ):
            status, _, _ = _http_request(
                f"{self.base_url}{endpoint}", method="POST",
                headers={"Content-Type": "application/json"},
                payload=payload,
            )
            self.assertEqual(status, 403, endpoint)
        status, _, body = _http_request(
            f"{self.base_url}/api/sign", method="POST",
            headers={"Content-Type": "application/json", "Origin": self.base_url},
            payload={},
        )
        self.assertEqual(status, 400, body)

    def test_canonical_standby_not_discovered_without_invocation(self):
        status, _, body = _http_request(f"{self.base_url}/api/upgrades?readyToSign=true")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), [])

    def test_standby_invocation_discovery_config_deps_and_validate(self):
        inv_task = self.repo / "standby/evm/tasks/delay-upgrade-activation"
        inv_config = inv_task / "config/mainnet"
        original_makefile = (inv_task / "Makefile").read_bytes()
        self.addCleanup(lambda: (inv_task / "Makefile").write_bytes(original_makefile))
        self.addCleanup(shutil.rmtree, inv_task / "config", ignore_errors=True)

        (inv_config / "validations").mkdir(parents=True)
        (inv_config / "README.md").write_text("# Fixture delay\n\nStatus: READY TO SIGN\n")
        base_profile = {
            "cmd": (
                "UPGRADE_ID=0 mise exec -- forge script --rpc-url http://127.0.0.1:1 "
                "../../standby/evm/tasks/delay-upgrade-activation/script/DelayUpgradeActivation.s.sol:DelayUpgradeActivation "
                "--sig sign(address[]) [] --sender 0x0000000000000000000000000000000000009999"
            ),
            "ledgerId": 0,
            "rpcUrl": "http://127.0.0.1:1",
            "skipTaskOriginValidation": True,
            "expectedDomainAndMessageHashes": {
                "address": "0x000000000000000000000000000000000000bEEF",
                "domainHash": "0x" + "11" * 32,
                "messageHash": "0x" + "22" * 32,
            },
            "stateOverrides": [],
            "stateChanges": [],
        }
        (inv_config / "validations/base-signer.json").write_text(json.dumps(base_profile))
        origin_profile = {
            key: value for key, value in base_profile.items() if key != "skipTaskOriginValidation"
        }
        origin_profile["taskOriginConfig"] = {"taskCreator": {"commonName": "fixture@example.invalid"}}
        (inv_config / "validations/security-council-signer.json").write_text(json.dumps(origin_profile))

        status, _, body = _http_request(f"{self.base_url}/api/upgrades?readyToSign=true")
        self.assertEqual(status, 200)
        discovered = json.loads(body)
        self.assertEqual([(item["id"], item["lifecycle"], item["network"]) for item in discovered], [
            ("delay-upgrade-activation", "standby", "mainnet"),
        ])
        status, _, body = _http_request(f"{self.base_url}/api/upgrade-config?network=mainnet&upgradeId=delay-upgrade-activation")
        self.assertEqual(status, 200)
        self.assertEqual(
            [opt["name"] for opt in json.loads(body)["configOptions"]],
            ["base-signer", "security-council-signer"],
        )

        # POST /api/install-deps must pass TASK_NETWORK on the make command line in the standby task dir.
        (inv_task / "Makefile").write_text(
            'ifneq ($(origin TASK_NETWORK),command line)\n'
            '$(error TASK_NETWORK must come from command line)\n'
            'endif\n'
            'deps:\n'
            '\t@test "$(TASK_NETWORK)" = mainnet\n'
            '\t@printf "%s" "$(TASK_NETWORK)" > config/mainnet/deps-result\n'
        )
        status, _, body = _http_request(
            f"{self.base_url}/api/install-deps", method="POST",
            headers={"Content-Type": "application/json", "Origin": self.base_url},
            payload={"upgradeId": "delay-upgrade-activation", "network": "mainnet"},
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body), {"success": True})
        self.assertEqual((inv_config / "deps-result").read_text(), "mainnet")

        # Validate both skipTaskOriginValidation and task-origin-enabled standby profiles.
        self._assert_profile_validates(
            "standby", "delay-upgrade-activation", "mainnet", "base-signer", base_profile,
            expected_cmd_fragment="DelayUpgradeActivation.s.sol:DelayUpgradeActivation",
        )
        self._assert_profile_validates(
            "standby", "delay-upgrade-activation", "mainnet", "security-council-signer", origin_profile,
            expected_cmd_fragment="DelayUpgradeActivation.s.sol:DelayUpgradeActivation",
        )

    def test_committed_validation_profiles_pass_contract(self):
        committed = []
        copied_configs = set()
        created_active_tasks = set()
        created_standby_dirs = set()
        for tree in ("active", "standby"):
            tasks_dir = ROOT / tree / "evm/tasks"
            if not tasks_dir.is_dir():
                continue
            for profile_path in sorted(tasks_dir.glob("*/config/*/validations/*.json")):
                task_id = profile_path.parents[3].name
                network = profile_path.parents[1].name
                committed.append((tree, task_id, network, profile_path))
                dest_task = self.repo / tree / "evm/tasks" / task_id
                src_task = ROOT / tree / "evm/tasks" / task_id
                if tree == "active" and dest_task not in created_active_tasks:
                    self.addCleanup(shutil.rmtree, dest_task, ignore_errors=True)
                    created_active_tasks.add(dest_task)
                if (src_task / "script").is_dir() and not (dest_task / "script").exists():
                    shutil.copytree(src_task / "script", dest_task / "script", symlinks=True)
                dest_cfg = dest_task / "config" / network
                if dest_cfg not in copied_configs:
                    if tree == "standby" and (dest_task / "config") not in created_standby_dirs:
                        self.addCleanup(shutil.rmtree, dest_task / "config", ignore_errors=True)
                        created_standby_dirs.add(dest_task / "config")
                    shutil.copytree(src_task / "config" / network, dest_cfg, symlinks=True)
                    src_sigs = src_task / "signatures" / network
                    dest_sigs = dest_task / "signatures" / network
                    if src_sigs.is_dir() and not dest_sigs.exists():
                        if tree == "standby" and (dest_task / "signatures") not in created_standby_dirs:
                            self.addCleanup(shutil.rmtree, dest_task / "signatures", ignore_errors=True)
                            created_standby_dirs.add(dest_task / "signatures")
                        shutil.copytree(src_sigs, dest_sigs, symlinks=True)
                    copied_configs.add(dest_cfg)
        for tree, task_id, network, profile_path in committed:
            with self.subTest(profile=str(profile_path.relative_to(ROOT))):
                profile_data = json.loads(profile_path.read_text())
                self._assert_profile_validates(tree, task_id, network, profile_path.stem, profile_data)
