# The shell on some machines injects a system PYTHONPATH (e.g. ROS) that shadows the venv.
unexport PYTHONPATH
RUN := uv run --no-sync

.PHONY: help setup lint format types test web fuzz check tck

help:             ## list targets
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | sed 's/:.*##/\t/'

setup:            ## install the package, dev tools and all extras
	uv sync --all-extras

lint:             ## ruff lint and format check
	$(RUN) ruff check .
	$(RUN) ruff format --check .

format:           ## apply ruff fixes and formatting
	$(RUN) ruff check --fix .
	$(RUN) ruff format .

types:            ## mypy --strict on the package
	$(RUN) mypy

test:             ## test suite
	$(RUN) pytest

web:              ## /app in Chromium with axe-core (needs Node.js; installs Chromium once)
	cd tests/web && npm ci --silent && npx playwright install chromium && PATH=$(CURDIR)/.venv/bin:$$PATH npm test

fuzz:             ## deep run of the extension params fuzzer (several seeds, slow)
	for seed in 1 2 3; do A2A_FUZZ_SEED=$$seed A2A_FUZZ_PAYLOADS=300 A2A_FUZZ_ALL=1 $(RUN) pytest -q tests/ext/test_fuzz_params.py --timeout 900 || exit 1; done

check: lint types test  ## everything CI runs except gitleaks, the TCK and the browser tests

tck:              ## A2A TCK MUST suite against a local conformance hub (clones the TCK into .tck/)
	TCK_DIR=$(CURDIR)/.tck ./conformance/run-tck.sh
