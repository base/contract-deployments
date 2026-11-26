# Register a release in ReleaseDirectory

Run this operation directly from `standby/evm/tasks/release-directory-register/`. Replace `<network>` on every command. Do not copy the task into active, or edit its Makefile, Solidity, or this guide for an invocation.

## Freshness review

Before invoking, confirm the target L2 `ReleaseDirectory` ABI still matches `register((uint256,address,bytes32,uint64,bool))` (selector `0xb2680555`), that its live L2 `owner()` equals the L2 alias of global `INCIDENT_MULTISIG` (`address(uint160(INCIDENT_MULTISIG) + 0x1111000000000000000000000000000000001111)`, which is `0x25646667cD30e52c0b458bAAcCB9fAdA7046f167` on mainnet), and that `pendingOwner() == address(0)`. Confirm `INCIDENT_MULTISIG` owners, threshold, and live nonce on L1, and confirm `OPTIMISM_PORTAL` is unpaused. A change to the target ABI, ownership role, `BASE_CONTRACTS_COMMIT`, or signing workflow requires another review of the canonical task before collecting signatures. The reviewed contracts pin is `385f21a41f277d287db92fffe88dca41299162ea`.

This flow executes directly through `INCIDENT_MULTISIG` on L1. It does not go through the ProxyAdmin owner, needs no Security Council approval, and needs no task-origin signatures, including on mainnet. The `gen-validation-cb` target explicitly skips task-origin validation in the generated `base-signer.json`. The signer tool still validates the simulation and transaction hashes.

## Configure and prepare

From the repository root, run `make new-task STANDBY_OP=release-directory-register TASK_NETWORK=<network>` to create `config/<network>/.env`, `config/<network>/README.md`, and task-root `status.json`. Global `config/<network>.env` supplies `L1_RPC_URL`, `L2_RPC_URL`, `L2_CHAIN_ID`, `LEDGER_ACCOUNT`, `INCIDENT_MULTISIG`, and `OPTIMISM_PORTAL`. Do not put `RECORD_STATE_DIFF` in the task `.env`; the signer tool injects it.

The invocation `.env` must contain:

```dotenv
BASE_CONTRACTS_COMMIT=385f21a41f277d287db92fffe88dca41299162ea
RELEASE_DIRECTORY=<l2-release-directory-address>
RELEASE_TARGET=<l2-deployed-contract-address>
RELEASE_RUNTIME_CODE_HASH=<32-byte-keccak256-runtime-code-hash>
ACTIVATION_TIME=<unix-timestamp-seconds>
```

Optionally add `SAFE_NONCE=<decimal-nonce>` when pre-signing a specific future L1 Safe nonce; omit it to use the live onchain Safe nonce.

Choose `ACTIVATION_TIME` with enough margin above `expected_L2_inclusion_time + activationDelay()`. Because an L1 `depositTransaction` succeeds even if the derived L2 call reverts, landing on L2 after `ACTIVATION_TIME - activationDelay()` would waste an L1 Safe nonce and revert on L2 with `ActivationTooEarly`.

The signer README (`config/<network>/README.md`) must start with a title and `Status: READY TO SIGN`. State the network, `RELEASE_DIRECTORY`, `RELEASE_TARGET`, `RELEASE_RUNTIME_CODE_HASH`, `ACTIVATION_TIME` (UTC and Unix), `L2_CHAIN_ID`, and the aliased `INCIDENT_MULTISIG` address. Keep task-root `status.json` current as the invocation progresses, and never place `status.json` under `config/<network>/`.

```sh
make TASK_NETWORK=<network> prepare
make TASK_NETWORK=<network> deps
make TASK_NETWORK=<network> build
make TASK_NETWORK=<network> validate
make TASK_NETWORK=<network> gen-validation-cb
```

`prepare` validates `.env` formats and enforces the exact reviewed `BASE_CONTRACTS_COMMIT` pin without contacting RPC. `deps` installs that reviewed pin into `active/evm/lib`. `build`, `validate`, `gen-validation-cb`, `sign-task`, `execute`, and `verify` run `check-deps` first, and every Forge invocation (including the command embedded in `base-signer.json` and replayed by `task-signing-tool`) runs through `scripts/standby-task.py run-release-directory-forge` to verify `active/evm/lib/{contracts,forge-std,solady}` (without symlinks escaping the pinned checkouts), `active/evm/foundry.toml`, canonical effective Forge config/remappings, and Solc `0.8.15` before running Forge. Because `active/evm/lib` is shared across tasks in this checkout, do not run another task's `make deps` concurrently while signing or executing. `validate` runs L1 portal/Safe prechecks and forks `L2_RPC_URL` to verify `owner() == applyL1ToL2Alias(INCIDENT_MULTISIG)`, `pendingOwner() == address(0)`, `activationDelay()`, unregistered status, non-EIP-7702 deployed bytecode, and exact `runtimeCodeHash` match. `gen-validation-cb` simulates the L1 Safe transaction calling `OptimismPortal2.depositTransaction` (gas limit `250,000`, value `0`, `isCreation = false`), asserts the L1 deposit access, replays `register(...)` on an L2 fork as the aliased Safe, checks before/after L2 state (including `owner()`, `pendingOwner() == address(0)`, inactive before `ACTIVATION_TIME`, and active at `ACTIVATION_TIME`), and writes `config/<network>/validations/base-signer.json`.

Inspect the generated `base-signer.json`: replace any generated contract-name or summary placeholders, and set `"allowDifference": true` with a description on the `OptimismPortal2` ResourceMetering storage change (`params`: `prevBlockNum`, `prevBoughtGas`, `prevBaseFee`, slot `0x...01`), because that packed slot updates on metered deposit events and varies with L1 block height and deposit gas purchases. Then verify on an internal machine and commit before collecting signatures:

```sh
make TASK_NETWORK=<network> check-validations
```

## Signer validation checklist

When signing in `task-signing-tool`:

```sh
make TASK_NETWORK=<network> sign-task
```

Choose the network, `release-directory-register`, and `Base Signer`. Signers verify:

1. **Safe & EIP-712 hashes:** `expectedDomainAndMessageHashes.address` matches `INCIDENT_MULTISIG`, and the domain hash and message hash displayed by the signer tool match the Ledger hardware wallet screen verbatim.
2. **Safe nonce:** The simulated Safe nonce matches the live L1 nonce (or the agreed `SAFE_NONCE`).
3. **L1 call target & value:** Exactly one `Call` (not `DelegateCall`) with `value = 0` to `OPTIMISM_PORTAL` calling `depositTransaction(RELEASE_DIRECTORY, 0, 250000, false, data)`.
4. **L2 inner calldata:** Selector `0xb2680555` (`register((uint256,address,bytes32,uint64,bool))`) encoding `(L2_CHAIN_ID, RELEASE_TARGET, RELEASE_RUNTIME_CODE_HASH, ACTIVATION_TIME, true)`.
5. **L1 state diff:** Only the L1 Safe nonce increment and the `OptimismPortal2` ResourceMetering storage slot (marked `allowDifference: true`) change on L1.
6. **L2 fork replay:** The Forge simulation exits 0, confirming `_postCheck` replayed the deposit as `applyL1ToL2Alias(INCIDENT_MULTISIG)` on the L2 fork and verified the stored `Release` record and activation window.

Collect the Safe threshold of signatures and concatenate them in ascending Safe owner-address order.

## Execute and verify

```sh
make TASK_NETWORK=<network> execute SIGNATURES=<concatenated-signatures>
```

Wait for L2 derivation of the L1 deposit block (typically a few minutes after L1 confirmation), then run post-execution verification directly against L2:

```sh
make TASK_NETWORK=<network> verify
```

`verify` checks `L2_CHAIN_ID`, `owner() == applyL1ToL2Alias(INCIDENT_MULTISIG)`, `pendingOwner() == address(0)`, and every field of `releaseOf(RELEASE_TARGET)` on live L2 state.

Forge broadcasts belong to task-scoped `records/<script>/<chain-id>/`. Mark each invocation `Status: EXECUTED` with its transaction link, or `Status: CANCELED` with the reason on a separate line. Update the matching step, `executed_tx`, and `last_updated` in task-root `status.json` in the same change, then run `make check-task-status` from the repository root.

## Archive the invocation

Archive only after every network configuration under this operation is executed or canceled and all final artifacts are committed. Fetch `main`, then run:

```sh
make TASK_NETWORK=<network> archive-task TASK_DATE=<YYYY-MM-DD>
```

Keep the operational PR unmerged until the dated archive under `archive/evm/<YYYY-MM-DD>-release-directory-register/` and standby invocation removals are committed. Canonical standby files must remain byte-for-byte identical to `origin/main`.
