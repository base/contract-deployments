# Rotate verifier hashes on zeronet

Status: [EXECUTED](https://hoodi.etherscan.io/tx/0x3a1213a45110aaec104ea9f3e67770721efd1e6563f589821afe12cf1a581dbe)

## Description

Register [`0x78d1d9eF8c5aCD45704860D928FE5B585549423F`](https://hoodi.etherscan.io/address/0x78d1d9eF8c5aCD45704860D928FE5B585549423F) ([deployment](https://hoodi.etherscan.io/tx/0x0f3744f0f3dd6e9452d08a9ede596b18d485d29f46a9983c3e0db2513f46f7e3)) instead of `0x50521128e3eB8708F05129D7B7283737D55a1936` for game type `621` on `DisputeGameFactory` (`0xd930e0cebd52d7c77b8f900de242e818506c5474`).
Update `TEE_IMAGE_HASH`, `ZK_RANGE_HASH` and `ZK_AGGREGATE_HASH` to support the `base/base` v1.5.7 prover; preserve every other constructor input.

Hash provenance:
- `ZK_RANGE_HASH` (`0x3318e30561fcda4d052a4546491cd1e97a6ed3b44f5b657257b064391962013c`) and `ZK_AGGREGATE_HASH` (`0x003bf461ab9a4e62f8383ed7222d04278e95c1d8c0cf3efa8e02f4aa1d936aad`): `just succinct vkeys --build` (SP1 v6.10.0, Docker on Podman) from `base/base` `releases/v1.5.7` ([`bb58b6532bac7e149ea160e80f47f4f65a7615af`](https://github.com/base/base/tree/bb58b6532bac7e149ea160e80f47f4f65a7615af)).
- `TEE_IMAGE_HASH` (`0x1d046f662cee9bcb549f0b2342cbea3c192c203ab1c16dfd15d110815a7e6c1c`, was `0x73181275ec86503b629510176b5bedec00309060b3f4ff5d8e55d9e83dad5cbd`): `cast keccak 0x26cd9703a06ab2b9cd6d7ada4cc1b711b7597be4083146259af8a819a9daee9ab78849657bd5c03a0c390d499a4913de`, the PCR0 of the Nitro enclave image built from the same commit.

Approvers: Base and Security Council through the ProxyAdmin owner Safe (`0x3d59999977e0896ee1f8783bb8251df16fb483e9`).

Facilitator instructions: [FACILITATOR.md](../../FACILITATOR.md).

## Sign

From the repository root:

```sh
make TASK_NETWORK=zeronet sign-task
```

Select `update-verifier-hashes` for zeronet, sign, and send the signature to the facilitator.
