_STANDBY_MK_DIR := $(dir $(lastword $(MAKEFILE_LIST)))
STANDBY_TASK_DIR := $(CURDIR)
include $(_STANDBY_MK_DIR)Task.mk

ifneq ($(filter archive-task,$(MAKECMDGOALS)),)
date_chars := 0 1 2 3 4 5 6 7 8 9 -
ifneq ($(call strip_identifier_chars,$(TASK_DATE),$(date_chars)),)
$(error invalid TASK_DATE)
endif
ifeq ($(strip $(TASK_DATE)),)
$(error invalid TASK_DATE: use TASK_DATE=YYYY-MM-DD)
endif
ifneq ($(words $(TASK_DATE)),1)
$(error invalid TASK_DATE)
endif
endif

.DEFAULT_GOAL := prepare

.PHONY: prepare
prepare: validate-config
