# Omnichannel Inventory Reservation & Allocation

PostgreSQL-coordinated inventory reservation and checkout service for five
warehouses and 200 stores. Replicas are stateless and identical; the allocator
is pure and the hard core is row-level compare-and-set plus same-transaction
ledger evidence.

## What is built

1. Problem and hard core: [docs/design.md](docs/design.md)
2. Consistency model and state machines: [docs/design.md](docs/design.md)
3. Failure handling and fault taxonomy: [docs/fault_taxonomy.md](docs/fault_taxonomy.md)
4. Schema and migrations: [app/migrations/001_init.sql](app/migrations/001_init.sql)
5. Reservation, checkout, recovery, and payment witness: `app/`
6. Checker and checker teeth: `harness/invariants.py`, [docs/checker_teeth.md](docs/checker_teeth.md)
7. Seeded chaos and mutation surfaces: `harness/chaos_v2.py`, `harness/mutation_suite.py`
8. Native verification evidence: [docs/phase5_evaluation.md](docs/phase5_evaluation.md)
9. Deliberate cuts and residual risk: [docs/claims.md](docs/claims.md)

## Native quick start

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[test]'
export DATABASE_URL=postgresql://user@localhost:5432/inventory
export PAYMENT_DATABASE_URL=postgresql://user@localhost:5432/inventory_payments
make verify
```

`make verify` uses native PostgreSQL when `VERIFY_DB_ONLY=1` (the default in
this checkout), applies all inventory and witness migrations, seeds a world,
runs the checker, and rejects skipped pytest tests. `make chaos` runs the
seeded scenario harness; `make mutate` runs the fast mutation gate and writes
[docs/mutation_report.md](docs/mutation_report.md).

## Docker deployment boundary

`docker-compose.yml`, nginx, and the two-replica topology are defined for
deployment. Docker was unavailable in the native verification environment, so
compose boot and nginx fan-out are reported as deferred in the evaluation; no
Docker result is represented as a native correctness result.

The implementation contract is in [AGENTS.md](AGENTS.md). Architecture and
deliberate decisions are tracked in [docs/design.md](docs/design.md).
