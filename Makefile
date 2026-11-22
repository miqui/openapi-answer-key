# One command per demo step. `make help` lists them.
#
#   make doctor        is this machine ready, and should I run live or replay?
#   make demo-good     the whole pipeline on the good spec, live. Passes the gate.
#   make demo-weak     the whole pipeline on the weak spec, live. Fails, and shows why.
#   make replay        both demos from the committed recordings. No network.
#   make demo-strict   argument validity: the good and the strict spec on the same boundary requests.
#   make replay-strict the same comparison from its recordings. No network.
#   make regrade-weak  argument validity: the weak spec's recorded run, graded with the strict schema.
#
# The single steps (lint, generate, tools, eval, gate) take SPEC=good, SPEC=weak or SPEC=strict.
# A live eval can be narrowed:  make demo-good TRIALS=1 CASES="searchFlights createBooking"

SPEC        ?= good
HANDWRITTEN ?= evals/handwritten.yaml
OPENLINT    := node_modules/.bin/openlint
AK          := uv run answer-key
INSPECTOR   := npx --yes @modelcontextprotocol/inspector@2.16.0

# Optional limits for a live eval.
EVAL_FLAGS  := $(if $(TRIALS),--trials $(TRIALS)) $(if $(CASES),--cases $(CASES)) $(if $(CONCURRENCY),--concurrency $(CONCURRENCY))

.PHONY: help setup doctor lint generate tools inspect eval gate test calibrate record \
        demo-good demo-weak replay replay-good replay-weak demo-strict replay-strict record-strict \
        regrade-weak clean

help: ## List the targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F ':.*## ' '{printf "  make %-13s %s\n", $$1, $$2}'

setup: ## Install the Python and Node dependencies at their pinned versions
	uv sync
	npm ci

doctor: ## Check Python, uv, Node, OpenLint, env vars and network; recommend live or replay
	@$(AK) doctor

# -- single pipeline steps ----------------------------------------------------

lint: ## Lint one spec for agent readiness with OpenLint (SPEC=good, weak or strict)
	$(OPENLINT) lint specs/flights.$(SPEC).yaml --ruleset .openlint.yaml

generate: ## Generate MCP tools, golden cases and the safety policy into build/
	$(AK) generate --spec specs/flights.$(SPEC).yaml --out build/$(SPEC) --deprecated expose

tools: generate ## Print the tool list the MCP server serves, through the MCP Inspector CLI
	$(INSPECTOR) --cli --method tools/list -- $(AK) serve --build build/$(SPEC)

inspect: generate ## Open the MCP Inspector web UI on the server
	$(INSPECTOR) $(AK) serve --build build/$(SPEC)

eval: ## Run the agent on every case, live, and apply the spec and judge checks
	$(AK) eval --build build/$(SPEC) --out build/$(SPEC)/results.json --handwritten $(HANDWRITTEN) $(EVAL_FLAGS)

gate: ## Apply the thresholds, write the scorecard, exit non-zero on failure
	$(AK) gate --results build/$(SPEC)/results.json --scorecard build/$(SPEC)/scorecard.md \
		$(if $(filter-out good,$(SPEC)),--baseline build/good/results.json)

test: ## Run the unit tests
	uv run pytest -q

calibrate: ## Ask Jev the hand-labelled questions and report how often it agrees
	$(AK) calibrate $(if $(REPLAY),--replay recordings/calibration.json,--record recordings/calibration.json)

# -- the demo -------------------------------------------------------------------

# The whole pipeline for one spec: lint -> generate -> evaluate -> gate.
#   $(1)  good or weak
#   $(2)  extra flags for `eval` (limits, --replay, --record)
#   $(3)  extra flags for `gate` (--baseline)
# Lint findings do not stop the run, so the weak spec still gets a scorecard.
# The pipeline fails if lint or the gate failed.
define pipeline
	@echo; echo "== 1/4  Lint            specs/flights.$(1).yaml"; \
	$(OPENLINT) lint specs/flights.$(1).yaml --ruleset .openlint.yaml; lint=$$?; \
	echo; echo "== 2/4  Generate        tools, golden cases, safety policy"; \
	$(AK) generate --spec specs/flights.$(1).yaml --out build/$(1) --deprecated expose || exit 2; \
	echo; echo "== 3/4  Evaluate        agent + spec checks + Jev"; \
	$(AK) eval --build build/$(1) --out build/$(1)/results.json $(2) || exit 2; \
	echo; echo "== 4/4  Gate"; \
	$(AK) gate --results build/$(1)/results.json --scorecard build/$(1)/scorecard.md $(3); gate=$$?; \
	if [ $$lint -ne 0 ] || [ $$gate -ne 0 ]; then \
		echo "  Pipeline FAILED for the $(1) spec  (lint exit $$lint, gate exit $$gate)"; echo; exit 1; \
	fi; \
	echo "  Pipeline PASSED for the $(1) spec"; echo
endef

demo-good: ## Whole pipeline on the good spec, live. Expected to pass
	$(call pipeline,good,$(EVAL_FLAGS),)

demo-weak: ## Whole pipeline on the weak spec, live. Expected to fail, with reasons
	$(call pipeline,weak,$(EVAL_FLAGS),--baseline build/good/results.json)

replay-good: ## Whole pipeline on the good spec from its recording. No network
	$(call pipeline,good,--replay recordings/good/run.json,)

replay-weak: ## Whole pipeline on the weak spec from its recording. No network
	$(call pipeline,weak,--replay recordings/weak/run.json,--baseline build/good/results.json)

replay: ## Both demos from the recordings, no network: good must pass, weak must fail
	@mkdir -p build; \
	$(MAKE) --no-print-directory replay-good; good=$$?; \
	$(MAKE) --no-print-directory replay-weak 2> build/replay-weak.err; weak=$$?; \
	grep -v '^make' build/replay-weak.err >&2; \
	if [ $$good -eq 0 ] && [ $$weak -ne 0 ]; then \
		echo "  Replay reproduced both results: the good spec passed and the weak spec failed."; echo; \
	else \
		echo "  Replay did NOT reproduce the expected results (good exit $$good, weak exit $$weak; expected 0 and non-zero)."; echo; exit 1; \
	fi

record: ## Run both specs live and save the recordings that `make replay` uses
	-$(call pipeline,good,--record recordings/good/run.json,)
	-$(call pipeline,weak,--record recordings/weak/run.json,--baseline build/good/results.json)

# -- argument validity ----------------------------------------------------------

# The good spec and the strict spec have the same schemas. The strict one explains
# nothing. Both get the same boundary requests (evals/validity.yaml), so whatever
# differs between the two runs comes from the descriptions and nothing else.
#   $(1)  extra flags for `eval` of the good spec     $(2)  the same for the strict spec
# This compares two runs. It prints both gates and does not fail on them.
define validity
	@echo; echo "== Lint            both specs pass"; \
	$(OPENLINT) lint specs/flights.good.yaml specs/flights.strict.yaml --ruleset .openlint.yaml || exit 2; \
	$(AK) generate --spec specs/flights.good.yaml --out build/validity-good --deprecated expose > /dev/null || exit 2; \
	$(AK) generate --spec specs/flights.strict.yaml --out build/validity-strict --deprecated expose > /dev/null || exit 2; \
	echo; echo "== Evaluate        the same boundary requests on each spec"; \
	$(AK) eval --build build/validity-good --out build/validity-good/results.json --handwritten evals/validity.yaml $(1) || exit 2; \
	$(AK) eval --build build/validity-strict --out build/validity-strict/results.json --handwritten evals/validity.yaml $(2) || exit 2; \
	echo; echo "== Gate            good spec"; \
	$(AK) gate --results build/validity-good/results.json --scorecard build/validity-good/scorecard.md; good=$$?; \
	echo "== Gate            strict spec"; \
	$(AK) gate --results build/validity-strict/results.json --scorecard build/validity-strict/scorecard.md \
		--baseline build/validity-good/results.json; strict=$$?; \
	echo "  Comparison done. Gate exit codes: good spec $$good, strict spec $$strict."; echo
endef

demo-strict: ## Argument validity, live: good and strict spec on the same boundary requests. Compares, does not gate
	$(call validity,$(EVAL_FLAGS),$(EVAL_FLAGS))

replay-strict: ## The same comparison from its recordings. No network
	$(call validity,--replay recordings/validity-good/run.json,--replay recordings/validity-strict/run.json)

record-strict: ## Run the comparison live and save its recordings
	$(call validity,--record recordings/validity-good/run.json,--record recordings/validity-strict/run.json)

# The weak spec has no constraints, so its own validity check cannot fail. Grading
# what the agent sent on the weak spec with the strict schema shows what it hid.
regrade-weak: ## Grade the weak spec's recorded run with the strict schema. No network
	@$(AK) generate --spec specs/flights.weak.yaml --out build/weak --deprecated expose > /dev/null || exit 2; \
	$(AK) generate --spec specs/flights.strict.yaml --out build/regrade-weak --deprecated expose > /dev/null || exit 2; \
	$(AK) eval --build build/weak --out build/regrade-weak/own-schema.json --replay recordings/weak/run.json || exit 2; \
	$(AK) eval --build build/regrade-weak --out build/regrade-weak/results.json \
		--replay recordings/weak/run.json --recorded-only || exit 2; \
	echo; echo "== The weak spec's run, graded with the WEAK spec's own schema"; \
	$(AK) gate --results build/regrade-weak/own-schema.json | grep -E "GATE|Argument validity"; \
	echo; echo "== The same run, graded with the STRICT schema"; \
	$(AK) gate --results build/regrade-weak/results.json --scorecard build/regrade-weak/scorecard.md \
		--baseline build/regrade-weak/own-schema.json; \
	echo "  Same calls, two schemas. The weak spec states no constraint, so its own check cannot fail."; echo

clean: ## Remove generated artifacts, results and scorecards
	rm -rf build
