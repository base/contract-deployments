# Validate the Release 20 registration

Do not sign from this document alone. The facilitator must generate `validations/base-signer.json` with `make TASK_NETWORK=mainnet gen-validation-cb` from the standby task directory, review the L1 Safe nonce and Portal ResourceMetering changes as described in [FACILITATOR.md](../../FACILITATOR.md), and run `make TASK_NETWORK=mainnet check-validations` on an internal machine. Require the same domain and message hashes in that validation. Recheck the L1 Safe nonce and queue before signing and before execution; stop on drift or a competing intent.

## Ledger EIP-712 hashes

| Value | Expected |
| --- | --- |
| Signing Safe (Ethereum, chain ID 1) | `0x14536667Cd30e52C0b458BaACcB9faDA7046E056` |
| Nonce | `108` |
| Domain hash | `0xf3474c66ee08325b410c3f442c878d01ec97dd55a415a307e9d7d2ea24336289` |
| Message hash | `0x50073aea55e2d72d8605eb4fbc033692a4f752ec5148d779c26522edad1b7c6e` |
| Safe transaction hash | `0x07e6da02ea58ee6b76f0b3c9506e824479bcef8395776eecdfc67d8d44c39d84` |

Compare the domain and message hashes separately against the Ledger screen. The Safe transaction hash is `keccak256(0x1901 || domainHash || messageHash)`; it is not the message hash.

## Exact signed intent

The Forge trace contains one Safe `Call` (operation `0`) to `0x49048044D57e1C92A77f79988d21Fa8fAF74E97e`, with value, `safeTxGas`, `baseGas`, and `gasPrice` all zero and both `gasToken` and `refundReceiver` the zero address. The full 388 bytes of Portal calldata matched an independently encoded `depositTransaction` wrapping the 164-byte `register` call. The Portal calldata Keccak-256 is `0x92d83a60e8b49d9937b401fa19bfa9dcd593424679a7aed7d0f6f83bea7c7f3a`.

- `depositTransaction(0xB92fe7A0C6f015f1b99e5023178407c4eAb9EE9D, 0, 250000, false, data)`
- `data = register((8453, 0x56BA072F583f85f52c19230A94875784f7A5f1e8, 0x18f407a5daa383d58f71ccd0032b973e2d0ae0878a484107726b860287c47d3b, 1796918400, true))`, selector `0xb2680555`

## L1 Forge simulation

The canonical `check()` and `sign(address[])` with an empty nested-Safe list passed on the [Ethereum fork at block 26,567,636](https://etherscan.io/block/26567636) (`0x9344e8f98a1d0abc2357a3bdc8c45c1b40d4e24692f5e4b957dd3664e3a710be`) and again at simulated `1796655600` (Mon Dec 7, 2026 15:00 UTC / 09:00 CST), producing identical hashes and deposit calldata. Forge 1.5.1 / Solidity 0.8.15 used local Safe threshold/approval overrides, not owner signatures. The Safe emitted `ExecutionSuccess` with the expected Safe transaction hash, and separate `domainSeparator()` and `getTransactionHash` calls on the same fork using the decoded transaction fields matched it (live nonce `108`). The Portal emitted one `TransactionDeposited` v0 event with the Safe's L2 alias `0x25646667cD30e52c0b458bAAcCB9fAdA7046f167` as the sender, the expected Directory as the target, zero mint/value, 250,000 gas, and the exact inner calldata. Forge also ran the template's L2 post-check.

To rerun the unsigned entry point, export `config/mainnet.env` and the task's `config/mainnet/.env`, use fork RPCs for the two anchors and leave `RECORD_STATE_DIFF` unset. From `active/evm` with the reviewed dependencies installed:

```sh
sender=$(cast call "$INCIDENT_MULTISIG" 'getOwners()(address[])' \
  --rpc-url "$L1_RPC_URL" --block 26567636 | tr -d '[]' | cut -d, -f1)
mise exec -- forge script --rpc-url "$L1_RPC_URL" --fork-block-number 26567636 \
  ../../standby/evm/tasks/release-directory-register/script/ReleaseDirectoryRegister.s.sol:ReleaseDirectoryRegister \
  --sig 'sign(address[])' '[]' --sender "$sender" -vvvv
```

## Base Anvil replay

On a separate [Base fork at block 66,636,879](https://basescan.org/block/66636879) (`0x38649f47a869af44aa978981a3ff808ea75a6b73187479c21183651878f24df9`), the unaliased L1 Safe was rejected with `NotOwner`. Replaying the L1 event's extracted sender, destination, value, gas limit, and payload at `1796655600` (Mon Dec 7, 2026 15:00 UTC / 09:00 CST) succeeded. The local transaction `0x386a803f498d08d97f26f11d78b5d65d79062ffee437ec02fa0d2ea345665f1d` used **121,396 of 250,000 gas** and emitted exactly one `ReleaseRegistered` for Settlement with the expected tuple. `releaseOf` matched the event; owner and pending owner were unchanged. `isEnabled` was false at `1796918399` and true at `1796918400` (Thu Dec 10, 2026 16:00 UTC / 10:00 CST). This is fork-only replay, not proof of live derivation or execution.

Timing guard (`activationDelay = 172800` s): on clean snapshots of the same Base fork, replaying the exact deposit at `1796745600` (Tue Dec 8, 2026 16:00:00 UTC / 10:00:00 CST, equal to `1796918400 - 172800`) succeeded (121,396 gas), while calling `register` one second later at `1796745601` (Tue Dec 8, 2026 16:00:01 UTC / 10:00:01 CST) reverted with `ActivationTooEarly(1796918400, 1796918401)` (`0xf982fb49`).

Safe owners plan to sign Monday morning Dec 7, 2026 CST. Confirm the Base receipt and live record, not just the L1 receipt. The contract cutoff for Base inclusion is **Tue Dec 8, 2026 16:00:00 UTC / 10:00:00 CST** (`1796918400 - 172800 = 1796745600`); leave margin ahead of that cutoff so L1 confirmation and L2 derivation land before `1796745600`.
