# All tests and checks of this project. "make" alone lists them.
# What contacts a real openWB begins with "live-" and is never part of another target.

PYTHON := .venv/bin/python
# How many tests run at the same time. Each process needs about 300 MB of memory.
JOBS := 4
AGREED := --i-have-the-owners-agreement

# Only given on the command line, never by accident from the environment
ifeq ($(origin AGREE),command line)
ifeq ($(AGREE),yes)
CONSENT := $(AGREED)
endif
endif
ifeq ($(origin DEVICE),command line)
OTHER_DEVICE := --host "$(DEVICE)"
endif

.DEFAULT_GOAL := help
.NOTPARALLEL:
.PHONY: help setup check lint types test test-broker topics hassfest simulator \
	live-read live-topics live-entities live-discovery live-search live-write live-restore

help: ## List everything
	@echo "Without a real openWB:"
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | grep -v '^live-' | \
		awk -F ':.*## ' '{printf "  make %-16s %s\n", $$1, $$2}'
	@echo
	@echo "With YOUR REAL openWB (see docs/live-tests.md):"
	@grep -E '^live-[a-z-]+:.*## ' $(MAKEFILE_LIST) | \
		awk -F ':.*## ' '{printf "  make %-16s %s\n", $$1, $$2}'

setup: ## Create the test environment (needs uv)
	uv venv --python 3.14 .venv
	scripts/install_test_requirements.sh $(PYTHON) uv pip install --python $(PYTHON)

check: lint types test ## Style, types and all tests, as in GitHub Actions

lint: ## Style
	$(PYTHON) -m ruff check .
	$(PYTHON) -m ruff format --check .

types: ## Types
	$(PYTHON) -m mypy

test: ## All tests with the simulated openWB, and their coverage
	$(PYTHON) -m pytest -n $(JOBS) --cov --cov-report=term --cov-report=json
	$(PYTHON) scripts/check_coverage.py

test-broker: ## Tests with a real Mosquitto and the simulated openWB (needs Docker)
	OPENWB2_BROKER_TESTS=1 $(PYTHON) -m pytest tests/test_real_broker.py

topics: ## Compare our topics with openWB's public list (needs the internet)
	$(PYTHON) scripts/check_topics.py

hassfest: ## Home Assistant's own validation (needs Docker on x86-64)
	docker run --rm -v "$(CURDIR)":/github/workspace ghcr.io/home-assistant/hassfest

simulator: ## Run the simulated openWB (needs Docker)
	$(PYTHON) -m dev

live-read: live-topics live-entities live-discovery ## All tests that only read

live-topics: ## Only reads: does openWB send all topics?
	$(PYTHON) scripts/live_check.py

live-entities: ## Only reads: are the values of the entities plausible?
	$(PYTHON) scripts/live_entities.py

live-discovery: ## Only reads: would openWB be offered? Another device: DEVICE=<address>
	$(PYTHON) scripts/live_discovery.py $(OTHER_DEVICE)

live-search: ## SENDS one search for updates, installs nothing. Needs AGREE=yes
	$(PYTHON) scripts/live_update_search.py $(CONSENT)

live-write: ## CHANGES SETTINGS and puts them back. Needs AGREE=yes
	$(PYTHON) scripts/live_write_test.py $(CONSENT)

live-restore: ## Puts back what live-write could not. Needs AGREE=yes
	$(PYTHON) scripts/live_write_test.py $(CONSENT) --restore
