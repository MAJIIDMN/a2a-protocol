# The shell on some machines injects a system PYTHONPATH (e.g. ROS) that shadows the venv.
unexport PYTHONPATH
RUN := uv run --no-sync

.PHONY: help setup lint format types test check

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

check: lint types test  ## everything CI runs except gitleaks
