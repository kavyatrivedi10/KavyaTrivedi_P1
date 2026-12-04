.PHONY: up down seed test check chaos load verify

PYTHON ?= python3

up:
	docker compose up --build -d

down:
	docker compose down

seed:
	$(PYTHON) -m harness.generator --seed "$${SEED:-1}" --sql /tmp/inventory-seed.sql --world /tmp/inventory-world.json
	if [ -n "$${DATABASE_URL:-}" ]; then $${PSQL_BIN:-psql} -q "$${DATABASE_URL}" < /tmp/inventory-seed.sql; else docker compose exec -T db psql -q -U inventory -d inventory < /tmp/inventory-seed.sql; fi

test:
	$(PYTHON) -m pytest

check:
	$(PYTHON) -m compileall -q app tests harness
	$(PYTHON) -m pytest

chaos:
	$(PYTHON) -m pytest -m chaos

load:
	$(PYTHON) -m harness.load --seed "$${SEED:-1}" --requests "$${REQUESTS:-1000}" --concurrency "$${CONCURRENCY:-50}" --replicas "$${REPLICAS:-8001,8002}" --mode "$${MODE:-mixed}"

verify:
	VERIFY_DB_ONLY="$${VERIFY_DB_ONLY:-1}" ./scripts/verify_phase1.sh
