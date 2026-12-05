# Omnichannel Inventory Reservation & Allocation

An inventory engine that has been attacked: 10/10 reduced seeded chaos runs
passed, 7/20 generic mutant scenarios were killed by named checker invariants,
3/4 held-out mutants were caught by named API contracts, and the 300-request
real-TTL leak run passed with 74 restarts. The full 50-seed run also passed
(`50/50`), but the reduced 10-seed tier is the submission gate for this speed
run.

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

## Quick start

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[test]'
export DATABASE_URL=postgresql://user@localhost:5432/inventory
export PAYMENT_DATABASE_URL=postgresql://user@localhost:5432/inventory_payments
make verify
```

The final panel command is `make panel PANEL_ARGS=--fast` for a scaled
rehearsal, or `make panel` for the full 5,000-attempt / real-TTL run. It prints
the kill/restart event, replay scoreboard, order-state counts, and checker
output. Panel results are not claimed here unless the command has actually
been run in the current environment.

`make verify` uses native PostgreSQL when `VERIFY_DB_ONLY=1` (the default in
this checkout), applies all inventory and witness migrations, seeds a world,
runs the checker, and rejects skipped pytest tests. `make chaos` runs the
seeded scenario harness; `make mutate` runs the fast mutation gate and writes
[docs/mutation_report.md](docs/mutation_report.md).

For the reduced Phase 5 gate:

```sh
CHAOS_SEEDS=10 make chaos
MUTATION_GENERIC_SEEDS=20 make mutate
```

Expected native verify output ends with `108 passed` and
`verify_phase1: PASS (database-only mode)`. The clean checker reports I1–I8,
M1–M4, O1–O3, and A1 as PASS; J1/J2 are explicit
`SKIPPED_NOT_QUIESCENT` when no event log exists.

## Verified native architecture

```text
HTTP/load clients -> app1 supervisor (verified) --+
                 -> app2 supervisor (verified) --+-> PostgreSQL 16 inventory
                                                +-> PostgreSQL payment witness
pure allocator <-------------------------------- snapshots

nginx + Docker Compose path: verified locally with Docker Desktop; see the
latest phase evaluation for the raw boot, health, fan-out, and log evidence.
```

## Results

- Healthy chaos: `10/10` reduced gate passed with all eight fault types; the
  separately executed full run was `50/50` and covered all nine failpoints.
- Mutation: `7/20` generic seeded scenarios were killed; targeted Phase 2–4
  evidence is retained in [docs/design.md](docs/design.md). The held-out pass
  was `3/4`; `PLAN_IGNORES_SAFETY` is proven equivalent at the API boundary
  because the SQL safety CAS still rejects the request.
- Allocator: the checked-in report has three baselines (nearest line, standard
  set-cover greedy, exact ours); seed 1 with 200 carts proved 100% of sampled
  exact plans optimal and exact ours was no worse than nearest on all 171
  solvable carts. See [docs/alloc_report.md](docs/alloc_report.md).
- Fill-rate report: demand `12748`, per-SKU capacity upper bound `1057`, and
  sampled greedy placement `761`; this is a quality metric, not a safety
  invariant.
- Detailed claims and commands are in [docs/claims.md](docs/claims.md) and
  [docs/phase5_evaluation.md](docs/phase5_evaluation.md).

## How I would defend this

**Why READ COMMITTED?** Single-row predicates are re-evaluated after lock
waits, so the latest committed row decides the race without SERIALIZABLE
abort/retry storms. **Why no global lock?** It would serialize unrelated
SKUs/nodes and cannot fence a paused replica.

**What stops a zombie?** Epoch compare-and-set fences database writes; the
payment provider is protected separately by deterministic payment references,
idempotent charge, and cancel-before-release. **Why DB time?** A single
PostgreSQL clock defines every expiry boundary despite replica clock skew.

**Why node-level holds?** The per-node stock identity and ledger replay are
exact; the trade-off is a potentially suboptimal waiting cart. **Why exact DP
and fallback?** Small carts get a proven certificate; the planner falls back
to the standard greedy set-cover baseline when the exact search budget is
exceeded. **What does a passing checker not prove?** It does not prove Docker,
Postgres failover, a real gateway, or untested OS/disk failure behavior.

## Cut list and residual risk

UI (clients may mishandle expiry), auth (trusted callers/tenants are absent),
real gateway (provider settlement/fraud/refund semantics), multi-region
(cross-region ordering), per-line splitting beyond fallback (possible
rejection/suboptimality), post-hold replanning (waiting carts can remain
suboptimal), hot-SKU sharding (single-row hotspot), Postgres failover (HA
behavior unverified), Docker/nginx CI (deployment path unverified), and the
optional dashboard/demo (not run in speed mode). GitHub Actions CI remains
unrun; local Docker Compose boot and fast-panel checker evidence are recorded
separately.

## Next week

Re-plan within held nodes, shard hot counters, add a real gateway adapter,
exercise Postgres HA, and tune adaptive sweep intervals.

## Docker deployment boundary

`docker-compose.yml`, nginx, and the two-replica topology are defined for
deployment. A local Docker Desktop run verified compose boot, healthy
PostgreSQL/app/payment/nginx services, nginx fan-out to both app replicas, and
an end-to-end reservation/release request. These deployment observations are
reported separately from native correctness results.

The implementation contract is in [AGENTS.md](AGENTS.md). Architecture and
deliberate decisions are tracked in [docs/design.md](docs/design.md).
The rubric-to-evidence map is [docs/submission_checklist.md](docs/submission_checklist.md).
