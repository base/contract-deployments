_SCRIPTS_DIR := $(dir $(lastword $(MAKEFILE_LIST)))
include $(_SCRIPTS_DIR)TaskNetwork.mk

ACTIVE_TASK_DIR := $(CURDIR)
include $(_SCRIPTS_DIR)../Makefile
include $(REPO_ROOT)/Multisig.mk

PROJECT_DIR := $(REPO_ROOT)/active/evm
ifneq ($(wildcard $(CURDIR)/foundry.toml),)
PROJECT_DIR := $(CURDIR)
endif

NETWORK_ENV := $(REPO_ROOT)/config/$(TASK_NETWORK).env
ifneq ($(wildcard config/*/network.env),)
$(error network.env is reserved for the archive snapshot)
endif
include $(NETWORK_ENV)
include config/$(TASK_NETWORK)/.env

SIGNER_TOOL_PATH := $(REPO_ROOT)/signer-tool
VALIDATIONS_DIR := $(CURDIR)/config/$(TASK_NETWORK)/validations
TASK_ORIGIN_DIR := $(CURDIR)/config/$(TASK_NETWORK)
SIGNATURE_DIR := $(CURDIR)/signatures/$(TASK_NETWORK)
RPC_URL := $(L1_RPC_URL)
