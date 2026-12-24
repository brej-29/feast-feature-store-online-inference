.PHONY: help setup demo data audit train verify test test-integration lint stack

PYTHON ?= python3
PY := .venv/bin/python

help:
	@echo "demo              website and API on http://localhost:8000 (no data or Docker needed)"
	@echo "audit             download the data and reproduce every result"
	@echo "train             retrain the served models and rebuild the demo cards"
	@echo "verify            compare live scoring with the bulk results"
	@echo "test / lint       fast tests / ruff and mypy"
	@echo "test-integration  tests against real Postgres and Kafka (needs Docker)"
	@echo "stack             the full pipeline in Docker"

.venv: requirements.txt requirements-dev.txt
	$(PYTHON) -m venv .venv
	.venv/bin/pip install -q -r requirements.txt -r requirements-dev.txt
	@touch .venv

setup: .venv

demo: setup
	$(PY) -m uvicorn services.api.app.main:app --port 8000

data: setup
	$(PY) -m pipelines.download sparkov paysim

audit: data
	$(PY) -m freshness.audit sparkov
	$(PY) -m freshness.audit paysim --sample-cards 0.25

train: data
	$(PY) -m pipelines.train
	$(PY) -m pipelines.demo

verify: data
	$(PY) -m pipelines.verify

test: setup
	$(PY) -m pytest -q -m "not integration"

test-integration: setup
	$(PY) -m pytest -q -m integration

lint: setup
	$(PY) -m ruff check .
	$(PY) -m mypy .

stack:
	docker compose up --build
