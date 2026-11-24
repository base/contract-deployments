# Accept ReleaseDirectory ownership

Run this operation directly from `standby/evm/tasks/release-directory-accept-ownership/`. Replace `<network>` on every command. Do not copy the task into active, or edit its Makefile, Solidity, or this guide for an invocation.

## Freshness review

Before invoking, confirm the target L2 `ReleaseDirectory` ABI still matches `acceptOwnership()` (selector `0x79ba5097`) and that its live L2 `pendingOwner()` equals the L2 alias of global `INCIDENT_MULTISIG` (`address(uint160(INCIDENT_MULTISIG) + 0x1111000000000000000000000000000000001111)`). Confirm `INCIDENT_MULTISIG` owners, threshold, and live nonce on L1, and confirm `OPTIMISM_PORTAL` is unpaused. The reviewed contracts pin is `385f21a41f277d287db92fffe88dca41299162ea`.

This flow executes directly through `INCIDENT_MULTISIG` on L1. It does not go through the ProxyAdmin owner, needs no Security Council approval, and needs no task-origin signatures, including on mainnet. The `gen-validation-cb` target explicitly skips task-origin validation in the generated `base-signer.json`.

## Configure and prepare

From the repository root, run `make new-task STANDBY_OP=release-directory-accept-ownership TASK_NETWORK=<network>` to create `config/<network>/.env`, `config/<network>/README.md`, and task-root `status.json`. Global `config/<network>.env` supplies `L1_RPC_URL`, `L2_RPC_URL`, `L2_CHAIN_ID`, `LEDGER_ACCOUNT`, `INCIDENT_MULTISIG`, and `OPTIMISM_PORTAL`. Do not put `RECORD_STATE_DIFF` in the task `.env`; the signer tool injects it.

The invocation `.env` must contain:

```dotenv
BASE_CONTRACTS_COMMIT=385f21a41f277d287db92fffe88dca41299162ea
RELEASE_DIRECTORY=<l2-release-directory-address>
EXPECTED_CURRENT_OWNER=<current-l2-owner-handing-off-ownership>
```

Optionally add `SAFE_NONCE=<decimal-nonce>` when pre-signing a specific future L1 Safe nonce; omit it to use the live onchain Safe nonce.

The signer README (`config/<network>/README.md`) must start with a title and `Status: READY TO SIGN`. State the network, `RELEASE_DIRECTORY`, `EXPECTED_CURRENT_OWNER`, and the aliased `INCIDENT_MULTISIG` address accepting ownership. Keep task-root `status.json` current as the invocation progresses, and never place `status.json` under `config/<network>/`.

```sh
make TASK_NETWORK=<network> prepare
make TASK_NETWORK=<network> deps
make TASK_NETWORK=<network> build
make TASK_NETWORK=<network> validate
make TASK_NETWORK=<network> gen-validation-cb
```

`prepare` validates `.env` formats without contacting RPC. `validate` runs L1 portal/Safe prechecks and forks `L2_RPC_URL` to verify `activationDelay()`, `owner() == EXPECTED_CURRENT_OWNER`, and `pendingOwner() == applyL1ToL2Alias(INCIDENT_MULTISIG)`. `gen-validation-cb` simulates the L1 Safe deposit (gas limit `150,000`, value `0`, `isCreation = false`), replays `acceptOwnership()` on an L2 fork as the aliased Safe, asserts `owner() == applyL1ToL2Alias(INCIDENT_MULTISIG)` and `pendingOwner() == address(0)`, and writes `config/<network>/validations/base-signer.json`.

Inspect `base-signer.json`: replace any generated placeholders, and set `"allowDifference": true` with a description on the `OptimismPortal2` ResourceMetering storage change (`params`: `prevBlockNum`, `prevBoughtGas`, `prevBaseFee`, slot `0x...01`), because that slot changes on every L1 block and would otherwise fail drift and signer checks. Then verify on an internal machine and commit before collecting signatures:

```sh
make TASK_NETWORK=<network> check-validations
```

## Signer validation checklist

When signing in `task-signing-tool`:

```sh
make TASK_NETWORK=<network> sign-task
```

Choose the network, `release-directory-accept-ownership`, and `Base Signer`. Signers verify:

1. **Safe & EIP-712 hashes:** `expectedDomainAndMessageHashes.address` matches `INCIDENT_MULTISIG`, and the domain hash and message hash match the Ledger hardware wallet screen verbatim.
2. **Safe nonce:** Matches the live L1 nonce (or the agreed `SAFE_NONCE`).
3. **L1 call target & value:** Exactly one `Call` with `value = 0` to `OPTIMISM_PORTAL` calling `depositTransaction(RELEASE_DIRECTORY, 0, 150000, false, 0x79ba5097)`.
4. **L2 inner calldata:** Selector `0x79ba5097` (`acceptOwnership()`, 4 bytes, no arguments).
5. **L1 state diff & L2 replay:** Only the L1 Safe nonce and the `OptimismPortal2` ResourceMetering slot (marked `allowDifference: true`) change on L1, and `_postCheck` replays on the L2 fork confirming `owner()` becomes the aliased Safe and `pendingOwner()` clears to `address(0)`.

Collect the Safe threshold of signatures and concatenate them in ascending Safe owner-address order.

## Execute and verify

```sh
make TASK_NETWORK=<network> execute SIGNATURES=<concatenated-signatures>
```

Wait for L2 derivation of the L1 deposit block, then verify directly against L2:

```sh
make TASK_NETWORK=<network> verify
```

Mark each invocation `Status: EXECUTED` with its transaction link, or `Status: CANCELED` with the reason on a separate line. Update task-root `status.json` in the same change, then run `make check-task-status` from the repository root.

## Archive the invocation

Archive only after every network configuration under this operation is executed or canceled and all final artifacts are committed. Fetch `main`, then run:

```sh
make TASK_NETWORK=<network> archive-task TASK_DATE=<YYYY-MM-DD>
```

Keep the operational PR unmerged until the dated archive under `archive/evm/<YYYY-MM-DD>-release-directory-accept-ownership/` and standby invocation removals are committed. Canonical standby files must remain byte-for-byte identical to `origin/main`.
