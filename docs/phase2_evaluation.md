# Phase 2 hardening evaluation

## Scope

This is a native PostgreSQL 16 verification. Docker is unavailable, so
compose boot, nginx, container health, and Docker fan-out are deferred. Two
identical Uvicorn replicas were started natively on ports 8001 and 8002 for
the database-backed checks.

## Evidence table

| check | command run | result | evidence |
|---|---|---|---|
| Environment | `python --version; pg_isready; psql "$DATABASE_URL" -c 'select version();'; docker --version` | PASS / DEFERRED | Python 3.12.16; `/tmp:5432 - accepting connections`; PostgreSQL 16.16; Docker unavailable |
| Docker deployment boundary | `docker compose up --build -d` | DEFERRED: no Docker | `DEFERRED: no Docker — compose boot, nginx, two replicas, health fan-out, and service logs` |
| Native two-replica boot | `./scripts/run_replicas.sh start; curl .../healthz` | PASS | `replica-8001` and `replica-8002` both returned `{"status":"ok"}` |
| Migration application and schema inspection | `make verify` migration loop and `psql \d` | PASS | 9 tables; stock identity/nonnegative checks; ledger append-only trigger; state checks; unique indexes printed |
| Generator same-seed determinism | generator seed 41 twice; `cmp` SQL and JSON | PASS | `same-seed SQL: identical`; `same-seed JSON: identical` |
| Generator different-seed variation | generator seeds 41 and 42; `cmp` | PASS | `different-seed SQL: differs`; `different-seed JSON: differs` |
| Seed shape | `make seed` and SQL aggregate queries | PASS | 5 warehouses, 200 stores, 50 SKUs, 1,200 units, 10,250 stock rows |
| Stock distribution | SQL warehouse/store and top-SKU queries | PASS | warehouses 900/75%; stores 300/25%; top SKU003 132 units |
| Clean checker | `python -m harness.invariants` | PASS for I1-I8/I6/I7; load checks deferred | I1, I2, I3, I4, I5, I8, I6, I7 all `PASS`; J1/J2 report `SKIPPED_NOT_QUIESCENT` without an event log; money prints `NOT IMPLEMENTED` |
| Checker teeth | `pytest -s tests/test_checker_teeth.py tests/test_checker_phase2.py` | PASS | `12 passed in 0.54s`; fabricated 409 and old-watermark-after-release both fail J1 as intended |
| Schema safety net | targeted pytest in `make verify` | PASS | targeted gate: `15 passed in 0.97s`, including checks, trigger, unique/state constraints, and legal stock-plus-ledger transaction |
| Row CAS smoke | `tests/test_row_cas_smoke.py` in targeted gate | PASS | included in `15 passed`; 200 rounds assert one winner per round |
| TASK G1 last-unit race | focused pytest with `-s` | PASS | `LAST_UNIT_ROUNDS=500`; `4 passed in 24.03s` combined focused run |
| TASK G2 hot-SKU load | `test_task_g2_hot_sku_2000_requests_preserve_invariants` | PASS | `TASK_G2_REQUESTS=2000`; `{"201": 9, "409": 1991}`; test passed in 3.12s |
| TASK G3 expiry without API traffic | `test_expiry_without_api_traffic` in full gate | PASS | direct DB assertion found `EXPIRED`, available restored to 10, reserved 0 |
| TASK G4 release/sweeper race | focused pytest with `-s` | PASS | `RELEASE_SWEEPER_RACE_ROUNDS=2000`; `RELEASE_WINS=20 EXPIRE_WINS=1980`; exactly one terminal ledger row per round |
| TASK G5 two sweepers | `test_task_g5_two_sweepers_release_expired_hold_once` | PASS | `TASK_G5_SWEEPER_RESULTS=[0, 1]`; one expiry winner and one ledger row |
| TASK G6 idempotency | focused pytest plus slow-owner test | PASS | `IDEMPOTENCY_REPLAY_REQUESTS=500`; combined focused run `4 passed in 24.03s`; slow-owner takeover returned `[201, 201]` with one reservation and one reserve ledger |
| TASK G7 deadlock | `test_task_g7_sorted_lock_order_has_no_deadlock` | PASS | `TASK_G7_RESULTS=[201, 201]`; `2 passed in 0.46s` with G5 |
| TASK G8 allocator/idempotency units | allocator tests and `test_task_g8...` | PASS | `TASK_G8_STATUSES=[201, 201, 422]`; unit tests passed |
| Exact J1 mixed workload | `harness.load --seed 202 --requests 2200 --concurrency 100 --mode mixed` then checker | PASS | `{"events": 3001, ... "409": 2656}`; `PASS J1 justified rejection: 0 unjustified 409 events` |
| Mutation end-to-end | native per-mutant `MUTANTS=...` runs using the scenarios in `scripts/verify_phase2_mutants.sh` | PASS | all six mutant checkers exited 1; same-seed healthy controls exited 0; matrix is in `docs/design.md` |
| Full zero-skip gate | `make verify` | PASS | `56 passed, 1 warning in 33.18s`; `verify_phase1: PASS (database-only mode)`; no pytest skips |

Raw focused concurrency output:

```text
LAST_UNIT_ROUNDS=500
.
RELEASE_SWEEPER_RACE_ROUNDS=2000
RELEASE_WINS=20 EXPIRE_WINS=1980
.
IDEMPOTENCY_REPLAY_REQUESTS=500
..
4 passed in 24.03s
```

Raw final gate output:

```text
== Steps 4-6: adversarial, schema, and CAS tests ==
...............                                                          [100%]
15 passed in 0.97s
== Step 8: zero-skip full test gate ==
........................................................                 [100%]
56 passed, 1 warning in 33.18s
verify_phase1: PASS (database-only mode)
```

## Defects found and fixed

| defect | evidence | fix |
|---|---|---|
| J1 used a later clock observation and could report false positives under mixed load | 2,000+ mixed requests initially produced unjustified 409s | reservation decisions now return ledger watermark, PostgreSQL snapshot, and decision xid; J1 replays visible ledger rows through that watermark |
| final contention fallback converted a failed CAS into a false definitive 409 and could commit partial work | mixed-load checker found I4/I7 failures | contention failure is caught outside the transaction; partial work rolls back before retry/fallback |
| slow idempotency owners had no business-write uniqueness fence | slow-owner takeover test | migration 003 adds partial unique `reservations(idempotency_key)`; stale takeover threshold is 5 PostgreSQL seconds |
| load harness did not log release-side HTTP/transport failures | mutation runs could abort without checker evidence | release failures are written as status 500/599 events and J2 checks them |
| sweeper sorted lines only inside each reservation | healthy short-TTL run produced PostgreSQL deadlocks | selected reservations are CASed first, then all batch lines are globally sorted by `(sku,node)` |
| Phase 2 checker still listed removed checks as NOT IMPLEMENTED | checker output contradicted implemented code | only deferred money invariants remain in the TODO table |
| migration runner omitted migrations 003 and 004 | clean verification would miss idempotency uniqueness and ledger xid | `scripts/verify_phase1.sh` now applies every sorted migration |

## Known gaps

| severity | gap |
|---|---|
| blocker for container deployment acceptance | Docker, nginx, compose health, and container log checks remain unexecuted because Docker is not installed |
| should-fix | J2 is an operational checker for API/worker errors, not a business invariant; production metrics are still needed |
| acceptable for Phase 2 | Checkout/CONFIRMING endpoint, payment gateway, orders, saga recovery, and real charging are intentionally Phase 3 scope |
| acceptable for Phase 2 | `SWEEPER_NO_CAS` is structurally covered and documented as equivalent because the normal transaction holds the row lock through state and stock updates |

## Rubric self-score

| rubric line | score (0-4) | justification |
|---|---:|---|
| Names the hard core before coding starts | 4 | Git history has design commit `44687f5` before schema code `1723ffc`; the design explicitly says the allocator is not the hard core |
| Consistency model chosen on purpose, failure modes stated | 4 | design has READ COMMITTED, why-not-SERIALIZABLE, why-no-global-lock, actor-labelled state machines, and the failure table |
| Checker has teeth | 4 | I1-I5 corruption tests, I6-I8/J1/J2 teeth, six killed mutants, and a 2,200-request J1 run with zero false positives |
| Schema is a safety net | 4 | `make verify` applied all migrations; checks, trigger, unique constraints, and legal-path tests passed |
| Diagram matches what is actually built | 3 | native two-replica/Postgres diagram matches executed scope; Docker/nginx is explicitly deferred |

## Verdict

**READY FOR PHASE 3 for the native PostgreSQL Phase 2 scope.**

There is one deployment blocker: Docker-dependent compose/nginx verification
is deferred. No business or checker blocker remains in the tested native
scope. Phase 3 must add checkout, payment, order, and saga behavior without
weakening the invariants documented here.
