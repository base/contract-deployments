# Rotate verifier hashes on sepolia

Status: [EXECUTED](https://sepolia.etherscan.io/tx/0xd30c0efbc607955d58ddc44d78df4d202b331a99e4347d0be899f6daf4d4427f)

## Description

Register [`0xBD53275Ae41202c3EcA97CBb1bDB7c8db5b4ea19`](https://sepolia.etherscan.io/address/0xBD53275Ae41202c3EcA97CBb1bDB7c8db5b4ea19) ([deployment](https://sepolia.etherscan.io/tx/0xbaca00be2f3535379c7dda340cb23b0e57a40e4dccf7788a467dd590b2acfbc7)) instead of `0x4234216f1648A8119c6E41e6C0C73956Ecc850Af` for game type `621` on `DisputeGameFactory` (`0xd6E6dBf4F7EA0ac412fD8b65ED297e64BB7a06E1`).
Update `TEE_IMAGE_HASH`, `ZK_RANGE_HASH` and `ZK_AGGREGATE_HASH` to support the `base/base` v1.5.7 prover; preserve every other constructor input.

Hash provenance:
- `ZK_RANGE_HASH` (`0x3318e30561fcda4d052a4546491cd1e97a6ed3b44f5b657257b064391962013c`) and `ZK_AGGREGATE_HASH` (`0x003bf461ab9a4e62f8383ed7222d04278e95c1d8c0cf3efa8e02f4aa1d936aad`): `just succinct vkeys --build` (SP1 v6.10.0, Docker on Podman) from `base/base` `releases/v1.5.7` ([`bb58b6532bac7e149ea160e80f47f4f65a7615af`](https://github.com/base/base/tree/bb58b6532bac7e149ea160e80f47f4f65a7615af)).
- `TEE_IMAGE_HASH` (`0x1d046f662cee9bcb549f0b2342cbea3c192c203ab1c16dfd15d110815a7e6c1c`, was `0x73181275ec86503b629510176b5bedec00309060b3f4ff5d8e55d9e83dad5cbd`): `cast keccak 0x26cd9703a06ab2b9cd6d7ada4cc1b711b7597be4083146259af8a819a9daee9ab78849657bd5c03a0c390d499a4913de`, the PCR0 of the Nitro enclave image built from the same commit.

Approvers: Base and Security Council through the ProxyAdmin owner Safe (`0x0fe884546476dDd290eC46318785046ef68a0BA9`).

Facilitator instructions: [FACILITATOR.md](../../FACILITATOR.md).

## Sign

From the repository root:

```sh
make TASK_NETWORK=sepolia sign-task
```

Select `update-verifier-hashes` for sepolia, sign, and send the signature to the facilitator.
