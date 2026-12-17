.PHONY: install dev-ui run lint test eval-offline eval-live tf-check

PYTHON ?= .venv/bin/python
ADK ?= .venv/bin/adk
PYTEST ?= .venv/bin/pytest
RUFF ?= .venv/bin/ruff

install:
	pip install -e ".[dev]"

# Bind strictly to localhost for local interactive testing
dev-ui:
	$(ADK) web --host 127.0.0.1 --port 8000 .

run:
	$(PYTHON) -m steam_concierge.runner

lint:
	$(RUFF) check steam_concierge tests evals
	$(RUFF) format --check steam_concierge tests evals

test:
	$(PYTEST) -v

eval-offline:
	$(PYTHON) evals/run_evals.py --mode offline

eval-live:
	$(PYTHON) evals/run_evals.py --mode live

tf-check:
	terraform -chdir=infra/terraform fmt -check -recursive
	terraform -chdir=infra/terraform init -backend=false
	terraform -chdir=infra/terraform validate
