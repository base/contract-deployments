ifneq ($(origin TASK_NETWORK),command line)
$(error TASK_NETWORK must be set on the command line: make TASK_NETWORK=<network> <target>)
endif
ifeq ($(strip $(TASK_NETWORK)),)
$(error TASK_NETWORK must not be empty)
endif
ifeq ($(strip $(REPO_ROOT)),)
$(error REPO_ROOT must be set; include the root Makefile before PauseSigning.mk)
endif

PAUSE_SIGNING_DIR := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))
PAUSE_TOOL_BIN := $(REPO_ROOT)/.tools/pause-bin
ifeq ($(strip $(PAUSE_TOOL_BIN)),)
$(error PAUSE_TOOL_BIN must not be empty)
endif
_PAUSE_EMPTY :=
_PAUSE_SPACE := $(_PAUSE_EMPTY) $(_PAUSE_EMPTY)
ifeq ($(filter /%,$(firstword $(subst $(_PAUSE_SPACE),_,$(PAUSE_TOOL_BIN)))),)
$(error PAUSE_TOOL_BIN must be an absolute path: $(PAUSE_TOOL_BIN))
endif

.PHONY: deps-pause sign-pause
deps-pause: bootstrap-mise
	@mkdir -p "$(PAUSE_TOOL_BIN)"
	@GOBIN="$(PAUSE_TOOL_BIN)" $(MISE_EXEC) go install github.com/base/eip712sign@v0.0.16

sign-pause: deps-pause
	@TASK_NETWORK="$(TASK_NETWORK)" L1_RPC_URL="$(L1_RPC_URL)" \
		INCIDENT_MULTISIG="$(INCIDENT_MULTISIG)" SYSTEM_CONFIG="$(SYSTEM_CONFIG)" \
		LEDGER_ACCOUNT="$(LEDGER_ACCOUNT)" MISE="$(MISE)" \
		PAUSE_TOOL_BIN="$(PAUSE_TOOL_BIN)" \
		bash "$(PAUSE_SIGNING_DIR)sign-pause.sh"
