# Validate the Release 20 registration

Do not sign from this document alone. The facilitator must generate `validations/base-signer.json` with `make TASK_NETWORK=mainnet gen-validation-cb` from the standby task directory, review the L1 Safe nonce and Portal ResourceMetering changes as described in [FACILITATOR.md](../../FACILITATOR.md), and run `make TASK_NETWORK=mainnet check-validations` on an internal machine. Require the same domain and message hashes in that validation. Recheck the L1 Safe nonce and queue before signing and before execution; stop on drift or a competing intent.

## Ledger EIP-712 hashes

| Value | Expected |
| --- | --- |
| Signing Safe (Ethereum, chain ID 1) | `0x14536667Cd30e52C0b458BaACcB9faDA7046E056` |
| Nonce | `108` |
| Domain hash | `0xf3474c66ee08325b410c3f442c878d01ec97dd55a415a307e9d7d2ea24336289` |
| Message hash | `0x25f6965735b12c49508f2b23050b4c215f1827660f7c4cfbad0beb3dd2baa4db` |
| Safe transaction hash | `0x6d81630cc2e205acd8d72fe1642a219ca9f13cbca0c2312f9cd1090e470849cf` |

Compare the domain and message hashes separately against the Ledger screen. The Safe transaction hash is `keccak256(0x1901 || domainHash || messageHash)`; it is not the message hash.

## Exact signed intent

The Forge trace contains one Safe `Call` (operation `0`) to `0x49048044D57e1C92A77f79988d21Fa8fAF74E97e`, with value, `safeTxGas`, `baseGas`, and `gasPrice` all zero and both `gasToken` and `refundReceiver` the zero address. The full 388 bytes of Portal calldata matched the prepared unsigned intent (packet SHA-256 `e89061ca4f7372f6b530a1d481b3636e663b9ce59f3ab4608b19817c2910c67e`). The Portal calldata Keccak-256 is `0x54e8aaac464f94230aab85155ba2b62fae36f7a361e19488a5e9f4b7e4f7f8c3`.

- `depositTransaction(0xB92fe7A0C6f015f1b99e5023178407c4eAb9EE9D, 0, 250000, false, data)`
- `data = register((8453, 0x56BA072F583f85f52c19230A94875784f7A5f1e8, 0x18f407a5daa383d58f71ccd0032b973e2d0ae0878a484107726b860287c47d3b, 1796673600, true))`, selector `0xb2680555`

## L1 Forge simulation

The canonical `check()` and `sign(address[])` with an empty nested-Safe list passed on the [Ethereum fork at block 26,559,407](https://etherscan.io/block/26559407) (`0x05e3a2c5e954133f28f3570c719ca57f30436b6dc86ab7dcfcffe980ebde81b7`). Forge 1.5.1 / Solidity 0.8.15 used local Safe threshold/approval overrides, not owner signatures. The Safe emitted `ExecutionSuccess` with the expected Safe transaction hash, and a separate `getTransactionHash` call on the same fork using the decoded transaction fields matched it. The Portal emitted one `TransactionDeposited` v0 event with the Safe's L2 alias `0x25646667cD30e52c0b458bAAcCB9fAdA7046f167` as the sender, the expected Directory as the target, zero mint/value, 250,000 gas, and the exact inner calldata. Forge also ran the template's L2 post-check.

To rerun the unsigned entry point, export `config/mainnet.env` and the task's `config/mainnet/.env`, use fork RPCs for the two anchors and leave `RECORD_STATE_DIFF` unset. From `active/evm` with the reviewed dependencies installed:

```sh
sender=$(cast call "$INCIDENT_MULTISIG" 'getOwners()(address[])' \
  --rpc-url "$L1_RPC_URL" --block 26559407 | tr -d '[]' | cut -d, -f1)
mise exec -- forge script --rpc-url "$L1_RPC_URL" --fork-block-number 26559407 \
  ../../standby/evm/tasks/release-directory-register/script/ReleaseDirectoryRegister.s.sol:ReleaseDirectoryRegister \
  --sig 'sign(address[])' '[]' --sender "$sender" -vvvv
```

## Base Anvil replay

On a separate [Base fork at block 66,142,100](https://basescan.org/block/66142100) (`0xac20898e1bf9c01521e38d26d277ae2de40feca8d53980b78ab17797b50c92c7`), the unaliased L1 Safe was rejected. Replaying the L1 event's extracted sender, destination, value, gas limit, and payload at `1796479200` (Dec 5, 2026 14:00 UTC / 08:00 CST) succeeded. The local transaction `0x2e55991a9988c20f54c0e3a0307e84374de5c0f11b72b1e5517f11e9fa6a0b03` used **121,396 of 250,000 gas** and emitted exactly one `ReleaseRegistered` for Settlement with the expected tuple. `releaseOf` matched the event; owner and pending owner were unchanged. `isEnabled` was false at `1796673599` and true at `1796673600` (Dec 7, 2026 20:00 UTC / 14:00 CST). This is fork-only replay, not proof of live derivation or execution.

Aim for confirmed Ethereum execution by Dec 5, 2026 13:30 UTC / 07:30 CST and confirmed Base registration by 14:00 UTC / 08:00 CST. Confirm the Base receipt and live record, not just the L1 receipt. Do not broadcast at or after 19:00 UTC / 13:00 CST. The contract cutoff for Base inclusion is 20:00 UTC / 14:00 CST (`1796673600 - 172800`); neither cutoff extends the 08:00 CST target.
