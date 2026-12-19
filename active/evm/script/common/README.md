# Common EVM Helpers

Reusable EVM operations live as pre-reviewed standby tasks under [`standby/evm/tasks/`](../../../../standby/evm/tasks/). Keep one-off task scripts inside their task directory under `active/evm/tasks/<task-id>/script/`.

This directory holds shared incident-response pause pre-signing helpers and the companion execution script under [`pause/`](pause/):

- [`pause/PauseSigning.mk`](pause/PauseSigning.mk) and [`pause/sign-pause.sh`](pause/sign-pause.sh) — shared Make include and helper script for pre-signing 20 sequential pause nonces with `eip712sign`.
- [`pause/PauseSuperchainConfig.s.sol`](pause/PauseSuperchainConfig.s.sol) — `MultisigScript` that executes the pre-signed `SuperchainConfig.pause(address(0))` call and verifies the chain is paused.
- [`pause/FACILITATOR.md`](pause/FACILITATOR.md) — integration and facilitation guide.
- [`pause/README.md`](pause/README.md) — signer instructions and recovery procedure.
