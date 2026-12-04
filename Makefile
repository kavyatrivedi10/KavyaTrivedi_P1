.PHONY: up down test check chaos

PYTHON ?= python3

up:
	docker compose up --build -d

down:
	docker compose down

test:
	$(PYTHON) -m pytest

check:
	$(PYTHON) -m compileall -q app tests harness
	$(PYTHON) -m pytest

chaos:
	$(PYTHON) -m pytest -m chaos
