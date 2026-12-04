.PHONY: up down seed test check chaos verify

PYTHON ?= python3

up:
	docker compose up --build -d

down:
	docker compose down

seed:
	$(PYTHON) -m harness.generator --seed "$${SEED:-1}" --sql /tmp/inventory-seed.sql --world /tmp/inventory-world.json
	docker compose exec -T db psql -U inventory -d inventory < /tmp/inventory-seed.sql

test:
	$(PYTHON) -m pytest

check:
	$(PYTHON) -m compileall -q app tests harness
	$(PYTHON) -m pytest

chaos:
	$(PYTHON) -m pytest -m chaos

verify:
	./scripts/verify_phase1.sh
