.PHONY: up down seed test check chaos mutate zombie leakcheck adversarial closeout-races load bench panel demo verify verify-long

PYTHON ?= python3

up:
	docker compose up --build -d

down:
	docker compose down

seed:
	$(PYTHON) -m harness.generator --seed "$${SEED:-1}" --sql /tmp/inventory-seed.sql --world /tmp/inventory-world.json
	if [ -n "$${DATABASE_URL:-}" ]; then $${PSQL_BIN:-psql} -q "$${DATABASE_URL}" < /tmp/inventory-seed.sql; else docker compose exec -T db psql -q -U postgres -d inventory < /tmp/inventory-seed.sql; fi
	if [ -n "$${PAYMENT_DATABASE_URL:-}" ]; then $${PSQL_BIN:-psql} -q "$${PAYMENT_DATABASE_URL}" -c "TRUNCATE payment_charges, payment_cancellations, payment_charge_attempts"; fi

test:
	$(PYTHON) -m pytest

check:
	$(PYTHON) -m compileall -q app tests harness
	$(PYTHON) -m pytest

chaos:
	$(PYTHON) -m harness.chaos_v2 --count "$${CHAOS_SEEDS:-50}"

mutate:
	$(PYTHON) -m harness.mutation_suite --generic-seeds "$${MUTATION_GENERIC_SEEDS:-20}"

zombie:
	$(PYTHON) -m harness.zombie

leakcheck:
	$(PYTHON) -m harness.leakcheck

adversarial:
	$(PYTHON) -m harness.payment_adversarial

closeout-races:
	$(PYTHON) -m harness.phase4_closeout

load:
	$(PYTHON) -m harness.load --seed "$${SEED:-1}" --requests "$${REQUESTS:-1000}" --concurrency "$${CONCURRENCY:-50}" --replicas "$${REPLICAS:-8001,8002}" --mode "$${MODE:-mixed}"

bench:
	$(PYTHON) -m harness.alloc_bench --seed "$${SEED:-1}" --carts "$${CARTS:-2000}" --output docs/alloc_report.md

panel:
	./harness/panel_run.sh $${PANEL_ARGS:-}

demo:
	./scripts/demo.sh

verify:
	VERIFY_DB_ONLY="$${VERIFY_DB_ONLY:-1}" ./scripts/verify_phase1.sh

verify-long:
	$(MAKE) verify
	CHAOS_SEEDS=10 $(MAKE) chaos
