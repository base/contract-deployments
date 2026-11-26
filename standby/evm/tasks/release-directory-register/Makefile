include $(shell git rev-parse --show-toplevel)/scripts/Standby.mk

SCRIPT_FILE := ../../standby/evm/tasks/$(notdir $(CURDIR))/script/ReleaseDirectoryRegister.s.sol
ifeq ($(PROJECT_DIR),$(CURDIR))
SCRIPT_FILE := script/ReleaseDirectoryRegister.s.sol
endif
SCRIPT_NAME := $(SCRIPT_FILE):ReleaseDirectoryRegister
CB_SENDER = $(shell $(MISE_EXEC) cast call $(INCIDENT_MULTISIG) "getOwners()(address[])" --rpc-url $(RPC_URL) | tr -d '[]' | cut -d',' -f1)

UPDATE_ENV = INCIDENT_MULTISIG=$(INCIDENT_MULTISIG) \
	OPTIMISM_PORTAL=$(OPTIMISM_PORTAL) \
	L2_RPC_URL=$(L2_RPC_URL) \
	L2_CHAIN_ID=$(L2_CHAIN_ID) \
	RELEASE_DIRECTORY=$(RELEASE_DIRECTORY) \
	RELEASE_TARGET=$(RELEASE_TARGET) \
	RELEASE_RUNTIME_CODE_HASH=$(RELEASE_RUNTIME_CODE_HASH) \
	ACTIVATION_TIME=$(ACTIVATION_TIME) \
	$(if $(strip $(SAFE_NONCE)),SAFE_NONCE=$(SAFE_NONCE))
SIGNER_FORGE_WRAPPER = python3 ../../scripts/standby-task.py run-release-directory-forge --
LOCAL_FORGE_WRAPPER = python3 "$(REPO_ROOT)/scripts/standby-task.py" run-release-directory-forge --

.PHONY: validate-config check-deps build validate gen-validation-cb execute verify
validate-config:
	@python3 $(REPO_ROOT)/scripts/standby-task.py check-release-directory-register --repo "$(REPO_ROOT)" --task "$(CURDIR)" --network "$(TASK_NETWORK)" --contracts-commit "$(BASE_CONTRACTS_COMMIT)"

deps: validate-config
clean-lib: validate-config
forge-deps: validate-config clean-lib

check-deps: validate-config
	@python3 $(REPO_ROOT)/scripts/standby-task.py check-release-directory-deps --project "$(PROJECT_DIR)"

sign-task: validate-config check-deps

build: validate-config check-deps bootstrap-mise
	cd $(PROJECT_DIR) && $(LOCAL_FORGE_WRAPPER) $(MISE_EXEC) forge build $(SCRIPT_FILE)

validate: validate-config check-deps bootstrap-mise
	cd $(PROJECT_DIR) && $(UPDATE_ENV) $(LOCAL_FORGE_WRAPPER) $(MISE_EXEC) forge script --rpc-url $(RPC_URL) $(SCRIPT_NAME) --sig "check()"

gen-validation-cb: validate-config check-deps deps-signer-tool
	$(call GEN_VALIDATION,$(SCRIPT_NAME),,$(CB_SENDER),base-signer.json,$(UPDATE_ENV) $(SIGNER_FORGE_WRAPPER))
	@python3 $(REPO_ROOT)/scripts/standby-task.py skip-origin "$(VALIDATIONS_DIR)/base-signer.json"

execute: validate-config check-deps bootstrap-mise
	$(call require_vars,execute,LEDGER_ACCOUNT RPC_URL SCRIPT_NAME SIGNATURES)
	cd $(PROJECT_DIR) && $(UPDATE_ENV) $(LOCAL_FORGE_WRAPPER) $(MISE_EXEC) forge script --rpc-url $(RPC_URL) $(SCRIPT_NAME) \
		--sig "run(bytes)" $(SIGNATURES) \
		--ledger --hd-paths $(LEDGER_HD_PATH) --broadcast -vvvv

verify: validate-config check-deps bootstrap-mise
	cd $(PROJECT_DIR) && $(UPDATE_ENV) $(LOCAL_FORGE_WRAPPER) $(MISE_EXEC) forge script \
		--rpc-url $(L2_RPC_URL) $(SCRIPT_FILE):VerifyReleaseDirectoryRegister --sig "run()"
