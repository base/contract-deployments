![Base](logo.png)

# contract-deployments

This repo contains execution code and artifacts related to Base contract deployments, upgrades, and calls. For actual contract implementations, see [base/contracts](https://github.com/base/contracts).

EVM operations have three lifecycles: pending one-off tasks in `active/evm/tasks/`, pre-reviewed dateless operations in `standby/evm/tasks/`, and historical dated tasks in `archive/evm/`.

<!-- Badge row 1 - status -->

[![GitHub contributors](https://img.shields.io/github/contributors/base/contract-deployments)](https://github.com/base/contract-deployments/graphs/contributors)
[![GitHub commit activity](https://img.shields.io/github/commit-activity/w/base/contract-deployments)](https://github.com/base/contract-deployments/graphs/contributors)
[![GitHub Stars](https://img.shields.io/github/stars/base/contract-deployments.svg)](https://github.com/base/contract-deployments/stargazers)
![GitHub repo size](https://img.shields.io/github/repo-size/base/contract-deployments)
[![GitHub](https://img.shields.io/github/license/base/contract-deployments?color=blue)](https://github.com/base/contract-deployments/blob/main/LICENSE)

<!-- Badge row 2 - links and profiles -->

[![Website base.org](https://img.shields.io/website-up-down-green-red/https/base.org.svg)](https://base.org)
[![Blog](https://img.shields.io/badge/blog-up-green)](https://base.mirror.xyz/)
[![Docs](https://img.shields.io/badge/docs-up-green)](https://docs.base.org/)
[![Discord](https://img.shields.io/discord/1067165013397213286?label=discord)](https://base.org/discord)
[![Twitter BuildOnBase](https://img.shields.io/twitter/follow/BuildOnBase?style=social)](https://x.com/BuildOnBase)

<!-- Badge row 3 - detailed status -->

[![GitHub pull requests by-label](https://img.shields.io/github/issues-pr-raw/base/contract-deployments)](https://github.com/base/contract-deployments/pulls)
[![GitHub Issues](https://img.shields.io/github/issues-raw/base/contract-deployments.svg)](https://github.com/base/contract-deployments/issues)

## Setup

### Toolchain (mise)

Foundry, Node.js, Bun, and Go are pinned in [`mise.toml`](mise.toml) so contributors and signers run identical versions. This prevents mismatches in domain separators, build artifacts, and generated signatures. Standby lifecycle commands also require Python 3.9 or newer on PATH and use only its standard library. On Linux, building `eip712sign` (installed by `make deps`) also needs the libudev headers: `libudev-dev` on Debian/Ubuntu, `systemd-devel` on Fedora/RHEL. macOS needs nothing extra.

`make sign-task`, `make deps`, and execution targets bootstrap the mise-managed toolchain automatically:

1. Installs [`mise`](https://mise.jdx.dev) to `~/.local/bin/mise` if it's not already present, using the vendored installer at [`scripts/install-mise.sh`](scripts/install-mise.sh).
2. Trusts the repo's `mise.toml` and runs `mise install` to fetch the pinned `foundry`, `node`, `bun`, and `go` versions.
3. Invokes every toolchain command through `mise exec --`, so the pinned versions are used without modifying your shell environment or `PATH`. This deliberately avoids conflicts with any existing `foundryup` or system-level installs.

> **Important — `mise` must be on your PATH for the signer-tool.** The generated validation files contain a `cmd` field with `mise exec --` (deliberately, so the JSON is portable across machines), and the signer-tool re-executes that command in a fresh shell. If `mise` is not on your PATH, that subprocess will fail with "command not found". `make bootstrap-mise` will warn you if this is the case. To fix it, add this to your shell config (e.g. `~/.zshrc` or `~/.bashrc`) and restart your shell:
>
> ```bash
> export PATH="$HOME/.local/bin:$PATH"
> ```
>
> Alternatively, install `mise` system-wide so it lands on your default PATH.

#### Verifying the pinned Foundry version (optional)

```bash
$ mise exec -- forge --version
forge Version: 1.5.1-...
Commit SHA: b0a9dd9ceda36f63e2326ce530c10e6916f4b8a2
```

The `Commit SHA` is the source of truth — it must match the commit pinned in `mise.toml`.

#### For contributors authoring new tasks (optional)

If you want bare `forge`/`cast`/`bun`/`go` invocations in your interactive shell to resolve to the pinned versions while you're working inside this repo, add mise's shell hook to your shell config:

```bash
# zsh
echo 'eval "$(mise activate zsh)"' >> ~/.zshrc
# bash
echo 'eval "$(mise activate bash)"' >> ~/.bashrc
```

This is purely a convenience for task authors — `make` targets work correctly without it.

### Running a task

Scaffold a new active task, add a network to an existing active task, or scaffold a standby invocation from the repository root with `make new-task`:

- New active task: `make new-task TASK_SLUG=<slug> TASK_NETWORK=<network> [TASK_DATE=YYYY-MM-DD]`
- Add a network to an active task: `make new-task TASK_ID=<task-id> TASK_NETWORK=<network>`
- New standby invocation: `make new-task STANDBY_OP=<operation> TASK_NETWORK=<network>`

Next, `cd` into the task directory under `active/evm/tasks/<task-id>/` or `standby/evm/tasks/<operation>/` and follow its `FACILITATOR.md` to configure `config/<network>/.env` and `config/<network>/README.md`, generate and check validation files (`make TASK_NETWORK=<network> check-validations`), keep the task-root `status.json` current (`make check-task-status` from the repository root), collect signatures, and execute. See [Task status and scaffolding](#task-status-and-scaffolding), [Standby operations](#standby-operations), and [Validation file drift checks](#validation-file-drift-checks) for lifecycle and verification rules.

Signers run `make sign-task` from the repository root (or follow the `Sign` section in `config/<network>/README.md`) and select the task and network in the signer UI.

## Network configuration

Global `config/<network>.env` files define stable addresses and network metadata. EVM tasks include the selected global file and their own `config/<network>/.env`. Stable `PROTOCOL_VERSIONS_PROXY` values belong in global config; incident-specific inputs belong in the invocation.

The network `.env` files contain:

- **Network metadata** — `NETWORK`, `L1_RPC_URL`, `L2_RPC_URL`, `L1_CHAIN_ID`, `L2_CHAIN_ID`, `LEDGER_ACCOUNT`
- **Admin addresses** — multisig addresses, proposer, challenger, batch sender, etc.
- **L1 contract addresses** — proxy admin, bridges, dispute game factories, system config, etc.
- **L2 contract addresses** — fee vaults, cross-domain messenger, standard bridge, etc.

All address variables are prefixed with `export` so they are available to child shell processes (Forge scripts, shell commands, etc.). Foundry scripts can access them via `vm.envAddress("VARIABLE_NAME")`.

> Update stable addresses in `config/<network>.env`. Override an address in an invocation only when that operation targets a different deployment.

## Directory structure

Active EVM tasks share the Foundry project under `active/evm/`, while each task owns its Makefile, facilitator guide, network configurations, signatures, and execution records. Reusable EVM operations live as pre-reviewed standby tasks under `standby/evm/tasks/`; `active/evm/script/common/pause/` provides shared incident-response pause pre-signing helpers and its execution script, and one-off scripts stay with their task.

```text
active/evm/
├── foundry.toml                 # shared Foundry configuration
├── script/
│   └── common/
│       └── pause/               # shared incident-response pause helpers and PauseSuperchainConfig.s.sol
└── tasks/
    └── <YYYY-MM-DD-task-name>/
        ├── Makefile             # task dependencies, validation, approvals, and execution
        ├── FACILITATOR.md       # network-agnostic facilitator procedure
        ├── status.json          # task progress across network invocations
        ├── script/              # optional one-off task scripts
        ├── config/
        │   └── <network>/
        │       ├── .env         # network-specific task inputs + BASE_CONTRACTS_COMMIT
        │       ├── addresses.json # generated network-specific deployment addresses
        │       ├── README.md    # status + description parsed by the signer tool
        │       └── validations/ # generated per-signer validation JSON
        ├── signatures/
        │   └── <network>/       # task-origin signatures when required
        └── records/
            └── <script>/<chain-id>/ # Forge broadcast records
```

### Task guides

- Task `README.md` files are for signers and should contain only the concise information needed to sign. For active EVM tasks, they live in `config/<network>/README.md`.
- `FACILITATOR.md` files are for facilitators and cover generating validation files, executing approvals, and executing the task. Some legacy tasks use the name `FACILITATORS.md` for this guide.

Run task commands from `active/evm/tasks/<task-id>/`. A task with multiple network configurations must require `TASK_NETWORK` on each Make command line, for example `make TASK_NETWORK=sepolia gen-validation-cb`; it must not rely on a mutable default or exported environment value. Keep the root `FACILITATOR.md` authoritative and network-agnostic, and make the need to replace `TASK_NETWORK=<network>` explicit. Per-network facilitator files are discouraged; if one is unavoidable for a materially different procedure, put only that procedural delta in `config/<network>/FACILITATOR.md` and link to it from the root guide.

One task directory represents one logical operation across its intended network rollouts. Add sibling `config/<network>/` directories and keep the task active until all intended networks are executed or canceled and their final artifacts are committed. Do not run `make archive-task` between network rollouts. Once every network is finalized and committed, archive from the repository root with `make archive-task TASK_ID=<task-id>`, which verifies finalized status, refuses uncommitted changes, ignored local files, and local build directories, and snapshots `foundry.toml` and `config/<network>/network.env`.

Incident-response pause helpers are documented in [`active/evm/script/common/README.md`](active/evm/script/common/README.md); other reusable operations live under `standby/evm/tasks/`. To install dependencies for the shared project without selecting a task, invoke the root Makefile with a project directory and explicit contracts commit:

```bash
make deps PROJECT_DIR="$PWD/active/evm" BASE_CONTRACTS_COMMIT=<commit>
```

`forge-deps` caches each `(BASE_CONTRACTS_COMMIT, BASE_FORGE_DEPS)` slot under `.deps/` at the repository root (outside `active/evm/` so Forge's `fs_permissions` cannot write to it), verifies a SHA-256 tree digest on every hit, and materializes an isolated writable copy into `$(PROJECT_DIR)/lib`. Clear the cache with `make clean-deps-cache`, override its location with `FORGE_DEPS_CACHE_DIR=<path>`, or bypass it for a fresh network install with `FORGE_DEPS_NO_CACHE=1`.

### Standby operations

Canonical standby tasks are dateless, pre-reviewed operations with no real network configuration or artifacts. Invoke directly from `standby/evm/tasks/<operation>/` by adding `config/<network>/.env`, a concise signer README with `Status: READY TO SIGN`, and a task-root `status.json`. Do not copy the task into active or edit its canonical Makefile, Solidity, or root `FACILITATOR.md` for an incident. Every Make command requires explicit command-line `TASK_NETWORK=<network>`, not an exported value or default.

Use the [upgrade-delay guide](standby/evm/tasks/delay-upgrade-activation/FACILITATOR.md), [verifier hash rotation guide](standby/evm/tasks/update-verifier-hashes/FACILITATOR.md), or `ReleaseDirectory` guides ([register](standby/evm/tasks/release-directory-register/FACILITATOR.md), [disable](standby/evm/tasks/release-directory-disable/FACILITATOR.md)) for exact commands. The verifier operation supports AggregateVerifier 0.3.0 at its reviewed contracts pin and replaces the former common verifier scripts. Standby tasks use the shared `active/evm` Foundry project, but each operation's dependency pin and build settings must be respected. Signer discovery includes an invocation only after JSON validations exist under `config/<network>/validations/`. The pinned `task-signing-tool` commit natively supports standby EVM tasks.

Pre-review does not replace incident-specific simulation. Re-review the canonical operation if the target ABI, ownership or responder role, base/contracts pin, or signing workflow changes. Keep addresses and other network-specific artifacts under `config/<network>/`; Forge records stay at task scope under `records/<script>/<chain-id>/`.

After execution or cancellation, finalize every present network's README and commit all final artifacts. Fetch main, then run `make TASK_NETWORK=<network> archive-task TASK_DATE=<YYYY-MM-DD>`. Pending sibling invocations block archival because task-scoped records cannot safely be split by network. The command refuses invalid identifiers, overwrites, and canonical differences from `origin/main`. It preserves all finalized networks and artifacts in `archive/evm/<YYYY-MM-DD>-<operation>/`, including the canonical task source, Foundry configuration, and global network snapshots. Only invocation directories are removed; canonical standby files remain byte-for-byte identical.

Keep the operational PR unmerged until all intended invocations are executed or canceled and the dated archive, final artifacts, and standby invocation removals are committed. On `main`, canonical standby must remain unchanged and contain no invocation-specific data before and after merge.

```text
standby/evm/tasks/<operation>/
├── Makefile
├── FACILITATOR.md
├── README.md
└── script/
    └── <operation>.s.sol
```

Invocation-only `config/`, `signatures/`, and `records/` directories and the task-root `status.json` are added during an incident and removed by archival. Later incidents reuse the canonical standby directory. Historical archives must not be edited or executed.

### Legacy tasks

Each legacy task (under a network directory, or `archive/legacy/`) has a directory structure similar to the following:

- **records/** Foundry will autogenerate files here from running commands
- **script/** place to store any one-off Foundry scripts
- **src/** place to store any one-off smart contracts (long-lived contracts should go in [base/contracts](https://github.com/base/contracts))
- **.env** place to store task-specific environment variables (contract addresses are inherited from the network-level `.env`)

## Task status and scaffolding

Every active task and every standby operation with a network invocation has one task-root `status.json`. Humans and the automation bot read and update the same file. Never put it under `config/<network>/`, because task-origin signing covers that directory and later status updates must not change the signed payload. A canonical standby operation without invocations must not have a status file; archival carries invocation status into the dated archive and removes it from standby.

[`scripts/task-status.schema.json`](scripts/task-status.schema.json) defines version 1. All fields are required and unknown fields are rejected. `schema_version` is `1`, `task` matches the task directory name, `kind` is `active` or `standby`, and `last_updated` is a UTC timestamp in `YYYY-MM-DDTHH:MM:SSZ` form. `networks` contains exactly the directories under the task's `config/` and must not be empty. Each network has:

- `step`, one of the lifecycle steps below.
- `pr`, the task's pull request URL in this repository, or `null` before one exists.
- `blocksec_ticket`, an HTTPS ticket URL, or `null` if none applies.
- `signatures`, an object keyed by validation file stem, such as `base-signer`, with nonnegative integer `collected` and positive integer `required` counts. Use `{}` until the required signer roles are known.
- `executed_tx`, a 32-byte hex transaction hash only when the step is `executed`; otherwise `null`.

| Step | Meaning |
| --- | --- |
| `authoring` | The facilitator is writing scripts and configuration. |
| `validation` | The facilitator is generating and checking simulation artifacts. |
| `review` | Reviewers are checking the task and validation files. |
| `ready_to_sign` | Reviewed validation files are ready for signers. |
| `collecting` | Signers are submitting signatures. |
| `ready_to_execute` | Required signatures and approvals are ready for execution. |
| `executed` | Execution succeeded and its transaction hash is recorded. |
| `canceled` | The invocation will not execute. |

The facilitator or bot updates the network step, links, signature counts, and `last_updated` when progress changes. The initial machine step is `authoring` even though the signer README starts with `Status: READY TO SIGN`; do not ask signers to sign until validations are reviewed. Finalize the signer README as `EXECUTED` or `CANCELED` and update `status.json` in the same change. The checker requires both final states to match and accepts only uppercase `EXECUTED` or `CANCELED`, optionally followed by an HTTP(S) URL, or `[EXECUTED](<url>)` or `[CANCELED](<url>)` with an HTTP(S) URL. Other final-looking formats are rejected.

Run these commands from the repository root. Provide exactly one selector and a command-line `TASK_NETWORK` with a matching global `config/<network>.env`. The date defaults to today; identifiers use lowercase letters, digits, and single hyphens, with slugs, operations, and networks starting with a letter.

```sh
make new-task TASK_SLUG=<slug> TASK_NETWORK=<network> TASK_DATE=YYYY-MM-DD
make new-task TASK_ID=<existing-active-task-id> TASK_NETWORK=<network>
make new-task STANDBY_OP=<operation> TASK_NETWORK=<network>
make check-task-status
```

The first mode creates `active/evm/tasks/<date>-<slug>/` with a shared Makefile skeleton, facilitator guide, tracked `script/` directory, network `.env`, signer README, and initial `status.json`. Implement the operation and fill in the empty contracts pin before using it. The second mode adds only a network config and status entry to an existing active task. The third adds a standby invocation without changing canonical files; follow the operation's facilitator guide to fill in its reviewed pin and required inputs. All modes refuse overwrites and leave generated validations, addresses, signatures, and records to the facilitator.

To adopt an existing task, run `python3 -B scripts/task-status.py add-network <task-dir> <network>` once for each existing network, then update its progress and final artifacts. The CLI refuses duplicate entries. `make check-task-status` validates all active tasks and invoked standby operations, including network directories, execution hashes, and finalized README consistency. The [task status workflow](.github/workflows/validate-task-status.yml) runs the checker and scaffolder tests on pull requests and pushes to main.

## CI script validation

The GitHub Actions workflow validates shared pause scripts and helpers, active task Solidity, and canonical standby Solidity on every pull request and push to `main`.

**What CI checks:**

1. `forge fmt --check script/` and `forge build` check the shared active project (`active/evm/script/`); `python3 -B scripts/check-active-evm-tasks.py fmt` and `python3 -B scripts/check-active-evm-tasks.py build` format-check and compile active EVM task scripts.
2. `forge fmt --root . --check standby/evm/tasks/ scripts/tests/*.sol` checks standby formatting. The delay script compiles against the shared active project's dependencies; verifier rotation builds and tests in an isolated fixture against its supported v8.4.0.rc2 pin.
3. `sh scripts/tests/run-standby-solidity.sh` tests delay invariants against local ProtocolVersions proxies. `STANDBY_OPERATION=update-verifier-hashes sh scripts/tests/run-standby-solidity.sh` installs the supported pin, format-checks and builds canonical scripts, and tests verifier deployment, prechecks, factory write scope, and postchecks without RPC or credentials.
4. `python3 -B -m unittest scripts.tests.test_standby_lifecycle -v` checks lossless archival and Make guards in temporary Git repositories without RPC or credentials.
5. `sh scripts/tests/run-signer-standby.sh` installs and builds the pinned signer (`npm ci --ignore-scripts` and `npm run build`), runs HTTP contract tests against its production Next.js server (strict production CSP smoke check, standby discovery, config API, `install-deps`, and validation of all committed task profiles), and runs local validation-generator tests for the delay, verifier, and `ReleaseDirectory` standby operations.

**How it works:**

- All tooling (Foundry, Node, Bun, Go) is installed by the [`jdx/mise-action`](https://github.com/jdx/mise-action) GitHub Action using the versions pinned in [`mise.toml`](mise.toml), so CI matches local signer environments.
- `make deps PROJECT_DIR="$PWD/active/evm"` installs dependencies into the shared `active/evm` Foundry project. `BASE_CONTRACTS_COMMIT` is supplied via the workflow's `env` block, since the shared project has no task `.env` of its own.
- Standby test runners create isolated temporary projects and invocation folders. They never generate canonical validations or access live networks.

**What CI does NOT do:**

- Does not run `forge script` (requires RPC URLs, env vars, and hardware wallets).
- Does not run tests against live networks. Standby tests use isolated local fixtures and credential stubs.
- Does not sign or execute live transactions. The signing entry smoke test replaces the UI process with a credential-free stub.

> See [`.github/workflows/validate-common-scripts.yml`](.github/workflows/validate-common-scripts.yml) for the full workflow definition.

## Validation file drift checks

Public CI runs `python3 scripts/validation-drift.py check` without RPC access. It checks that every pending active or standby network invocation has exactly its declared signer JSON files. Each file's `taskInputs` fingerprint covers the task Makefile, task scripts, the Forge script path in `cmd`, their repo-owned Solidity imports, the root `config/<network>.env`, and every file under the task's `config/<network>/` except `validations/`, `README.md`, and `prestate.json`. The prestate is a baseline for post-execution checks, not an input to the signed call. Directory scans exclude untracked files ignored by Git; tracked files remain inputs. Script paths resolve from the task directory when it has its own `foundry.toml` and the script exists there, otherwise from `active/evm`; remappings come from the project the script resolved in. Bare imports that do not match an explicit remapping or an existing project-local file are dependencies and are not hashed, even when libraries are not installed. An invocation is skipped only when exactly one `Status:` line appears in the first 20 README lines and its value is `EXECUTED` or `CANCELED`, optionally followed by an HTTP(S) URL or formatted as a Markdown link. Pending invocation directories with a README or validations but no `.env` fail the check. Canonical standby tasks without invocations need no validation files.

The fingerprint check supports task directories with a Makefile and `config/<network>/`. Stamping skips other layouts with a notice, and the offline check skips task directories without a Makefile with a notice.

The fingerprint does not cover shared Make includes (the root `Makefile`, `Multisig.mk`, `scripts/Task.mk`, `scripts/Standby.mk`), the signer tool pin, or Forge settings in `foundry.toml`. Hashing them would flag every pending invocation on each shared-tooling change. Changes to those files can still alter generated validation files, so only `check-validations` catches that drift.

Before collecting signatures, after any change to fingerprinted inputs, and after changes to shared Make includes, the signer tool pin, or Forge settings, run `make TASK_NETWORK=<network> check-validations` from the active or standby task directory on a machine with internal RPC access. It requires gen-validation targets and a committed validations directory. It regenerates all signer files into a temporary directory, compares them with the committed files, and removes the temporary files without changing the committed ones. The comparison ignores root `taskOriginConfig` and facilitator edits to `name`, `description`, and `allowDifference` inside state overrides, state changes, and balance changes. For networks other than `mainnet`, it also ignores root `skipTaskOriginValidation` and `hideTaskOriginSkippedPage`; on `mainnet`, both fields must match. A mainnet task that does not go through the ProxyAdmin owner and needs the opt-out must set it in its gen-validation recipe, for example `jq '.skipTaskOriginValidation = true' $(VALIDATIONS_DIR)/base-signer.json > $(VALIDATIONS_DIR)/base-signer.json.tmp && mv $(VALIDATIONS_DIR)/base-signer.json.tmp $(VALIDATIONS_DIR)/base-signer.json` after `GEN_VALIDATION`, so regeneration reproduces it and reviewers see it in the Makefile; a hand-added mainnet opt-out fails the check. When the committed entry has `allowDifference: true`, it also ignores that entry's `before`, `after`, and `value` fields. Other differences, including transaction commands, hashes, addresses, storage keys, and input fingerprints, fail the check.

To adopt a fingerprint or fix drift, regenerate with the task's `gen-validation-*` targets on an internal machine and review the diff before committing. `GEN_VALIDATION` stamps `taskInputs` automatically. Do not hand-edit `cmd` or simulated values to make a check pass.

## Multisig macro convention

Active and standby EVM task Makefiles use global macros defined in [`Multisig.mk`](Multisig.mk) for multisig operations:

| Macro              | Purpose                                                         | Key arguments                                             |
| ------------------ | --------------------------------------------------------------- | --------------------------------------------------------- |
| `MULTISIG_APPROVE` | Approve a transaction (nested safe hierarchy)                   | `(address_list, signatures)`                              |
| `MULTISIG_EXECUTE` | Execute an approved transaction onchain                         | `(signatures)`                                            |
| `GEN_VALIDATION`   | Generate a validation JSON file for signers via the signer-tool | `(script_name, safe_addr, sender, output_file, env_vars)` |

Two helper macros are also available for tasks that need nonce offset calculations or address manipulation:

| Macro        | Purpose                                                    | Key arguments    |
| ------------ | ---------------------------------------------------------- | ---------------- |
| `GET_NONCE`  | Fetch the current nonce of a Safe contract onchain         | `(safe_address)` |
| `ADDR_UPPER` | Convert an address to uppercase (for env var construction) | `(address)`      |

Signing is handled externally by the [task-signing-tool](https://github.com/base/task-signing-tool).

Active EVM task Makefiles under `active/evm/tasks/<task-id>/` include `$(shell git rev-parse --show-toplevel)/scripts/Task.mk` (as scaffolded by `make new-task`), which includes the root `Makefile` and `Multisig.mk`, enforces command-line `TASK_NETWORK`, blocks archived `network.env` snapshots, loads the global and task-network `.env` files, sets `PROJECT_DIR := $(REPO_ROOT)/active/evm`, and sets the signer and validation variables (`SIGNER_TOOL_PATH`, `VALIDATIONS_DIR`, `TASK_ORIGIN_DIR`, `SIGNATURE_DIR`, and `RPC_URL := $(L1_RPC_URL)`):

```makefile
include $(shell git rev-parse --show-toplevel)/scripts/Task.mk

TASK_DIR := tasks/<task-id>
# Override RPC_URL := $(L2_RPC_URL) for L2-targeted operations
SCRIPT_NAME := $(TASK_DIR)/script/MyScript.s.sol:MyScript
```

Standby EVM task Makefiles under `standby/evm/tasks/<operation>/` include `$(shell git rev-parse --show-toplevel)/scripts/Standby.mk`, which includes `scripts/Task.mk` and adds standby `archive-task` and `prepare` targets.

Tasks that generate validation files should use `GEN_VALIDATION` with the `deps-signer-tool` prerequisite (which checks out and installs the signer-tool; standby tasks also depend on `validate-config`):

```makefile
gen-validation: deps-signer-tool
	$(call GEN_VALIDATION,$(SCRIPT_NAME),,$(SENDER),base-signer.json,)
```

Task Makefiles should use these macros rather than inline `forge script` / `eip712sign` / `bun run` invocations. The known exception is incident-response pause pre-signing (see [`active/evm/script/common/pause/PauseSigning.mk`](active/evm/script/common/pause/PauseSigning.mk)), which pre-signs 20 future nonces with `eip712sign` while `execute-*` uses `MULTISIG_EXECUTE`.

## Task origin signing

The root `Makefile` provides three targets for generating cryptographic attestations (sigstore bundles) that prove who created and facilitated a task. Scaffolded active task Makefiles inherit them via `scripts/Task.mk` (older tasks include `../../../../Makefile`), and standby task Makefiles inherit them via `scripts/Standby.mk`. Task-origin validation is required only for `mainnet` scripts that go through the ProxyAdmin owner.

| Target                                                 | Purpose                                                                                    |
| ------------------------------------------------------ | ------------------------------------------------------------------------------------------ |
| `make TASK_NETWORK=<network> sign-as-task-creator`     | Attest authorship of the task (run once `config/<network>/` and validations are finalized) |
| `make TASK_NETWORK=<network> sign-as-base-facilitator` | Attest Base team facilitation                                                              |
| `make TASK_NETWORK=<network> sign-as-sc-facilitator`   | Attest Security Council facilitation                                                       |

All three targets depend on `deps-signer-tool` (which checks out and installs the [task-signing-tool](https://github.com/base/task-signing-tool)) and create `SIGNATURE_DIR` automatically. Active and standby task Makefiles set two variables so signatures live outside the signed directory and never mutate the signed payload:

| Variable          | Active / standby value                 | Root Makefile default                  | Description                                 |
| ----------------- | -------------------------------------- | -------------------------------------- | ------------------------------------------- |
| `TASK_ORIGIN_DIR` | `$(CURDIR)/config/$(TASK_NETWORK)`     | `$(CURDIR)`                            | Directory covered by task-origin signing    |
| `SIGNATURE_DIR`   | `$(CURDIR)/signatures/$(TASK_NETWORK)` | `$(CURDIR)/../signatures/$(TASK_NAME)` | Directory where sigstore bundles are stored |

Never place `status.json` under `config/<network>/`, since task-origin signing covers `TASK_ORIGIN_DIR`. Non-mainnet networks, or mainnet tasks that do not go through the ProxyAdmin owner, may opt out of task-origin validation with `skipTaskOriginValidation: true` at the root of each validation file (on `mainnet`, set this in the `gen-validation` recipe so `check-validations` reproduces it).
