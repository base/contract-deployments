# Rotate verifier hashes on zeronet

Status: READY TO SIGN

## Description

Register `<replacement-address>` instead of `0x50521128e3eB8708F05129D7B7283737D55a1936` for game type `621` on `DisputeGameFactory` (`0xd930e0cebd52d7c77b8f900de242e818506c5474`).
Update `TEE_IMAGE_HASH`, `ZK_RANGE_HASH` and `ZK_AGGREGATE_HASH` to support the `base/base` v1.5.7 prover; preserve every other constructor input.

Hash provenance:
- `ZK_RANGE_HASH` (`0x3318e30561fcda4d052a4546491cd1e97a6ed3b44f5b657257b064391962013c`) and `ZK_AGGREGATE_HASH` (`0x003bf461ab9a4e62f8383ed7222d04278e95c1d8c0cf3efa8e02f4aa1d936aad`): `just succinct vkeys --build` (SP1 v6.10.0, Docker on Podman) from `base/base` `releases/v1.5.7` ([`bb58b6532bac7e149ea160e80f47f4f65a7615af`](https://github.com/base/base/tree/bb58b6532bac7e149ea160e80f47f4f65a7615af)).
- `TEE_IMAGE_HASH` (`0x1d046f662cee9bcb549f0b2342cbea3c192c203ab1c16dfd15d110815a7e6c1c`, was `0x73181275ec86503b629510176b5bedec00309060b3f4ff5d8e55d9e83dad5cbd`): `cast keccak 0x<PCR0>`, the PCR0 of the Nitro enclave image built from the same commit.

Approvers: Base and Security Council through the ProxyAdmin owner Safe (`0x3d59999977e0896ee1f8783bb8251df16fb483e9`).

Facilitator instructions: [FACILITATOR.md](../../FACILITATOR.md).

## Sign

From the repository root:

```sh
make TASK_NETWORK=zeronet sign-task
```

Select `update-verifier-hashes` for zeronet, sign, and send the signature to the facilitator.
