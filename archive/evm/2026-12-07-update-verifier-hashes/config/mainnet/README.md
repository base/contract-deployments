# Rotate verifier hashes on mainnet

Status: [EXECUTED](https://etherscan.io/tx/0x488747a22b807ffb211791bafd50ae81f4ce4664ca54134575e70403b7e4ebdf)

## Description

Register [`0x25bc6CC6B8731D038d87c5Ca1cB707f16F927f46`](https://etherscan.io/address/0x25bc6CC6B8731D038d87c5Ca1cB707f16F927f46) ([deployment](https://etherscan.io/tx/0xca19665e86f8ba89ce22c715ef81893376ed06800d9ca2ecc08a5cfb03dbedaf)) instead of `0xc08b8fFAF04Abb1d7013B74a0E57Eccbd7fa5A70` for game type `621` on `DisputeGameFactory` (`0x43edB88C4B80fDD2AdFF2412A7BebF9dF42cB40e`).
Update `TEE_IMAGE_HASH`, `ZK_RANGE_HASH` and `ZK_AGGREGATE_HASH` to support the `base/base` v1.5.7 prover; preserve every other constructor input.

Hash provenance:
- `ZK_RANGE_HASH` (`0x3318e30561fcda4d052a4546491cd1e97a6ed3b44f5b657257b064391962013c`) and `ZK_AGGREGATE_HASH` (`0x003bf461ab9a4e62f8383ed7222d04278e95c1d8c0cf3efa8e02f4aa1d936aad`): `just succinct vkeys --build` (SP1 v6.10.0, Docker on Podman) from `base/base` `releases/v1.5.7` ([`bb58b6532bac7e149ea160e80f47f4f65a7615af`](https://github.com/base/base/tree/bb58b6532bac7e149ea160e80f47f4f65a7615af)).
- `TEE_IMAGE_HASH` (`0x1d046f662cee9bcb549f0b2342cbea3c192c203ab1c16dfd15d110815a7e6c1c`, was `0x73181275ec86503b629510176b5bedec00309060b3f4ff5d8e55d9e83dad5cbd`): `cast keccak 0x26cd9703a06ab2b9cd6d7ada4cc1b711b7597be4083146259af8a819a9daee9ab78849657bd5c03a0c390d499a4913de`, the PCR0 of the Nitro enclave image built from the same commit.

Approvers: Base and Security Council through the ProxyAdmin owner Safe (`0x7bB41C3008B3f03FE483B28b8DB90e19Cf07595c`).

Facilitator instructions: [FACILITATOR.md](../../FACILITATOR.md).

## Sign

From the repository root:

```sh
make TASK_NETWORK=mainnet sign-task
```

Select `update-verifier-hashes` for mainnet, sign, and send the signature to the facilitator.
