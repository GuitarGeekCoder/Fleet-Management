.PHONY: format stylecheck

PYTHON ?= python

format:
	$(PYTHON) -m ruff format backend
	npm --prefix frontend run format

stylecheck:
	$(PYTHON) -m ruff check backend
	$(PYTHON) -m ruff format --check backend
	npm --prefix frontend run lint
	npm --prefix frontend run format:check
