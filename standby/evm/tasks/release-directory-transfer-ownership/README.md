# Transfer ReleaseDirectory ownership

This standby operation starts or cancels a two-step ownership transfer on an L2 `ReleaseDirectory` through an L1 `OptimismPortal2` deposit transaction sent by the Incident Multisig (whose L2 alias is the directory `owner()`). It has no network invocation until a facilitator adds configuration and validation.

Use [FACILITATOR.md](FACILITATOR.md) without changing canonical files. Signers read `config/<network>/README.md`, whose initial status must be `READY TO SIGN`.
