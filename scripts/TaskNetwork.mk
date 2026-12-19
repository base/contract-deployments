ifneq ($(origin TASK_NETWORK),command line)
$(error TASK_NETWORK is required on the command line, e.g. make TASK_NETWORK=<network> $(MAKECMDGOALS))
endif

identifier_chars := a b c d e f g h i j k l m n o p q r s t u v w x y z 0 1 2 3 4 5 6 7 8 9 -
strip_identifier_chars = $(if $(strip $(2)),$(call strip_identifier_chars,$(subst $(firstword $(2)),,$(1)),$(wordlist 2,$(words $(2)),$(2))),$(1))
ifneq ($(call strip_identifier_chars,$(TASK_NETWORK),$(identifier_chars)),)
$(error invalid TASK_NETWORK)
endif
ifeq ($(strip $(TASK_NETWORK)),)
$(error invalid TASK_NETWORK)
endif
ifneq ($(words $(TASK_NETWORK)),1)
$(error invalid TASK_NETWORK)
endif
