# Register Base DEX Router Release 20 Settlement

Status: READY TO SIGN

The [Base Signer validation](validations/base-signer.json) is included. Before signing, confirm the Ethereum Incident Safe nonce is still `108`; stop if it has changed.

Ethereum mainnet: the Incident Multisig (`0x14536667Cd30e52C0b458BaACcB9faDA7046E056`, 3-of-12) makes a single zero-value call to the Base OptimismPortal. Its alias (`0x25646667cD30e52c0b458bAAcCB9fAdA7046f167`) registers Settlement on Base mainnet (`L2_CHAIN_ID=8453`).

- ReleaseDirectory: [`0xB92fe7A0C6f015f1b99e5023178407c4eAb9EE9D`](https://basescan.org/address/0xB92fe7A0C6f015f1b99e5023178407c4eAb9EE9D)
- Settlement: [`0x56BA072F583f85f52c19230A94875784f7A5f1e8`](https://basescan.org/address/0x56BA072F583f85f52c19230A94875784f7A5f1e8)
- Settlement runtime code hash: `0x18f407a5daa383d58f71ccd0032b973e2d0ae0878a484107726b860287c47d3b`
- Activation: `1796673600` (Dec 7, 2026 20:00 UTC / 14:00 CST)

From `standby/evm/tasks/release-directory-register/`, run `make TASK_NETWORK=mainnet sign-task`. Select `mainnet` → `release-directory-register` → `Base Signer`. Compare both Ledger hashes to [VALIDATION.md](VALIDATION.md#ledger-eip-712-hashes) before signing and send your signature to the facilitator. See the [facilitator guide](../../FACILITATOR.md) for preparation and post-execution verification.
