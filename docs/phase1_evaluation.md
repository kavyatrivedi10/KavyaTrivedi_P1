# Phase 1 evaluation

## Scope and environment

This run used native PostgreSQL 16. Docker-dependent deployment checks are
explicitly deferred, as requested. The agent shell did not inherit the
interactive shell's PATH or `DATABASE_URL`, so the commands used the activated
`.venv`, PostgreSQL 16 binaries under Homebrew, and the explicit local URL
`postgresql://animesh@localhost:5432/inventory`.

Raw environment evidence:

```text
python --version
Python 3.12.16

/opt/homebrew/Cellar/postgresql@16/16.16/bin/pg_isready
/tmp:5432 - accepting connections

/opt/homebrew/Cellar/postgresql@16/16.16/bin/psql postgresql://animesh@localhost:5432/inventory -c "select version();"
PostgreSQL 16.16 (Homebrew) on aarch64-apple-darwin27.2.0, compiled by Apple clang 21.0.0, 64-bit

DATABASE_URL used by the verification shell:
postgresql://animesh@localhost:5432/inventory
```

## 1. Check evidence

| check | command/run | result | evidence |
|---|---|---|---|
| Native Python/Postgres environment | `python --version`, `pg_isready`, `psql ... select version()` | PASS | Python 3.12.16; PostgreSQL 16.16; server accepting connections. |
| Compose boot, two replicas, nginx, mock payment | `docker compose up --build -d` | DEFERRED: no Docker | Docker is explicitly out of scope for this run. |
| Native migrations | `psql ... -f app/migrations/001_init.sql` and `002_idempotency_owner_updated.sql` | PASS | Tables and migration 002 applied successfully. |
| Schema inspection | `\dt`, `\d stock`, `\d stock_ledger`, `\d reservations`, `\d idempotency`, `\d sagas`, `\d orders` | PASS | 9 required tables; checks, trigger, index, uniques, and idempotency fields observed. |
| 20 healthz calls / replica fan-out | `curl localhost:8080/healthz` x20 | DEFERRED: no Docker | nginx and replicas are Docker-dependent. |
| Service logs | `docker compose logs` | DEFERRED: no Docker | Docker-dependent. |
| Same-seed SQL determinism | generator seed 41 twice + `cmp` | PASS | `same-seed SQL: identical`. |
| Same-seed JSON determinism | generator seed 41 twice + `cmp` | PASS | `same-seed JSON: identical`. |
| Different-seed divergence | generator seed 42 + `cmp` | PASS | `different-seed SQL: differs`; `different-seed JSON: differs`. |
| Seed counts/distribution | `make seed` + native psql aggregates | PASS | 5 warehouses, 200 stores, 50 SKUs, 1,200 units, 10,250 stock rows; 75% warehouse / 25% store. |
| Clean checker | `python -m harness.invariants` | PASS | I1-I5 PASS; all three deferred checks print NOT IMPLEMENTED. |
| Checker teeth | `pytest tests/test_checker_teeth.py` | PASS | `7 passed in 0.43s`. |
| Schema safety net | `pytest tests/test_schema_safety.py` | PASS | `7 passed in 0.43s`. |
| CAS smoke | `pytest tests/test_row_cas_smoke.py` | PASS | `1 passed in 0.37s`; 200 rounds are inside the test. |
| Full suite, zero skips | `python -m pytest -rs` | PASS | `29 passed, 1 warning`; no skipped tests. |
| DB-only end-to-end gate | `make verify` | PASS | `verify_phase1: PASS (database-only mode)`; Docker rows explicitly DEFERRED. |

Raw seed/checker output:

```text
same-seed SQL: identical
same-seed JSON: identical
different-seed SQL: differs
different-seed JSON: differs

   kind    | nodes
-----------+-------
 store     |   200
 warehouse |     5

 skus | total_units | stock_rows
------+-------------+------------
   50 |        1200 |      10250

 node_group | units | share_pct
------------+-------+-----------
 stores     |   300 |     25.00
 warehouses |   900 |     75.00

  sku   | units
--------+-------
 SKU003 |   132
 SKU001 |   121
 SKU002 |   121
 SKU005 |   112
 SKU004 |    97

PASS I1 identity: 0 offending rows
PASS I2 nonnegative counters: 0 offending rows
PASS I3 ledger replay: 0 offending rows
PASS I4 active reserved lines: 0 offending rows
PASS I5 confirmed sold lines: 0 offending rows
NOT IMPLEMENTED money invariants: money invariants are deferred
NOT IMPLEMENTED justified rejection: justified-rejection checks are deferred
NOT IMPLEMENTED no expired hold after window: expired-hold window checks are deferred
```

Raw end-to-end gate output:

```text
DEFERRED: no Docker — compose boot, nginx, two replicas, health fan-out, and service logs
/tmp:5432 - accepting connections
same-seed SQL: identical
same-seed JSON: identical
different-seed SQL: differs
different-seed JSON: differs
== Step 3: clean checker ==
PASS I1 identity: 0 offending rows
PASS I2 nonnegative counters: 0 offending rows
PASS I3 ledger replay: 0 offending rows
PASS I4 active reserved lines: 0 offending rows
PASS I5 confirmed sold lines: 0 offending rows
== Steps 4-6: adversarial, schema, and CAS tests ==
...............                                                          [100%]
15 passed in 0.93s
== Step 8: zero-skip full test gate ==
.............................                                            [100%]
29 passed, 1 warning in 1.54s
verify_phase1: PASS (database-only mode)
```

## 2. Defects found and fixed

| defect | discovery | fix | commit |
|---|---|---|---|
| Native verification could not use `make seed` or `make verify` without Docker | Native execution setup | Added `DATABASE_URL`/native `psql` seed path and DB-only verifier mode with explicit Docker DEFERRED output. | `7388ad6` |
| `idempotency` lacked `owner` and `updated_at` | Schema inspection/code review | Added migration 002 without editing committed migration 001. | `7388ad6` |
| Checker stubs were labelled `TODO`, not `NOT IMPLEMENTED` | Clean checker output | Changed CLI output to explicit `NOT IMPLEMENTED`. | `7388ad6` |
| FastAPI 0.165.1 crashed Starlette `TestClient` with the installed telemetry stack | Full pytest: health test failure | Pinned FastAPI to the compatible 0.115 line. | `7388ad6` |
| Corruption tests committed dropped CHECK constraints and contaminated later tests | First targeted run: 2 failures | Wrapped temporary corruption in explicit rollback transactions. | `1b385fc` |
| Required checker-teeth, schema-safety, and CAS tests were missing | Test inventory before implementation | Added 7 + 7 + 1 real PostgreSQL tests. | `1b385fc` |

No test was weakened to make a failure pass.

## 3. Step 7 code review

| review item | result and evidence |
|---|---|
| Identity and non-negative stock checks | YES — `app/migrations/001_init.sql:13-19` has non-negative checks and `available + reserved + sold = initial`. |
| Unique order/saga relationships | YES — `001_init.sql:45` and `:57`; schema inspection showed `orders_reservation_id_key` and `sagas_order_id_key`. |
| Reservation expiry index | YES — `001_init.sql:31-32`; psql showed `reservations_state_expires_idx`. |
| Idempotency owner/updated_at | YES — `002_idempotency_owner_updated.sql:1-3`; psql showed both columns. |
| Append-only ledger | YES — `001_init.sql:92-104`; psql showed BEFORE DELETE OR UPDATE trigger. |
| I3 replay semantics | YES — `harness/invariants.py:65-84` computes `initial + SUM(delta_*)`; reverse-I3 test passed. |
| Failpoint/mutant no-op defaults | YES — `app/infra/failpoints.py:7-15`, `app/infra/mutants.py:6-8`, and `tests/test_infra_controls.py`; full suite passed. |
| Application clock use | YES — grep produced no `datetime.now` or `time.time` matches in `app/`. |
| Locks/SERIALIZABLE | YES — grep produced no `LOCK TABLE`, `pg_advisory`, `SERIALIZABLE`, or `FOR UPDATE` matches in `app/`. |
| Design contents | YES — `docs/design.md:54` “Why not SERIALIZABLE?”, `:65` “Why no global lock?”, `:151` failure table, `:170` node-level holds, `:179` cut list, and `:82`/`:92` CONFIRMING transitions. |
| Design-before-schema history | YES — `44687f5 docs: define phase 1 correctness design` precedes `1723ffc feat: add phase 1 schema and invariant checker`. |

Raw forbidden-pattern grep:

```text
=== forbidden application clock/locking patterns ===
(no output)
```

## 4. Rubric scores

| rubric line | score (0-4) | justification |
|---|---:|---|
| Names the hard core before coding starts | 4 | Design commit `44687f5` precedes schema commit `1723ffc`; design explicitly names never oversell, never leak a hold, never double-charge. |
| Consistency model chosen on purpose, failure modes stated | 4 | READ COMMITTED/CAS, SERIALIZABLE rationale, global-lock rationale, and failure table are present and reviewed at the cited lines. |
| Checker has teeth | 4 | I1-I5 corruption cases passed, including reverse I3 where I1 passes and I3 fails; 7 checker-teeth tests passed. |
| Schema is a safety net | 4 | Seven schema tests passed, including CHECKs, ledger trigger UPDATE/DELETE, both uniques, state checks, and legal stock+ledger transaction. |
| Diagram matches what is actually built | 3 | Native schema, DB verifier, and app boundaries match; Docker topology remains explicitly deferred and unverified. |

## 5. Known gaps and final verdict

| severity | gap |
|---|---|
| should-fix | Docker Compose boot, nginx routing, two-replica health fan-out, and service logs remain deferred because Docker is unavailable. |
| acceptable for Phase 1 | Money, justified-rejection, and expired-window checks remain intentionally NOT IMPLEMENTED stubs. |
| acceptable for Phase 1 | Business reservation/allocation/payment logic has not started. |

**READY FOR PHASE 2** for the native-Postgres Phase 1 scope. The database
schema, invariants, corruption tests, schema safety net, and 200-round CAS
primitive all pass with zero skipped tests. Complete the deferred Docker
deployment checks before treating the containerized deployment as release-ready.
