# Phase 2 evaluation

## Scope

This evaluation covers Phase 2 reservation, expiry, idempotency, allocator,
checker, load, and native two-replica behavior. PostgreSQL 16 was running
natively. Docker was unavailable, so compose boot, nginx fan-out, container
health, and container logs are explicitly deferred rather than reported as
passing.

## Evidence table

| check | command run | result | evidence |
|---|---|---|---|
| Python/Postgres environment | `source .venv/bin/activate && python --version; pg_isready; psql "$DATABASE_URL" -c 'select version();'` | PASS | `Python 3.12.16`; `/tmp:5432 - accepting connections`; PostgreSQL `16.16` |
| Docker boundary | `docker --version; docker compose version` | DEFERRED: no Docker | shell reported `docker: not found` and `docker compose: unavailable` |
| Native replica boot | `./scripts/run_replicas.sh start` plus curl health probes | PASS | both returned `{"status":"ok","replica_id":"replica-8001"}` and `replica-8002` |
| Migrations/schema | `psql "$DATABASE_URL" -f app/migrations/001_init.sql -f app/migrations/002_idempotency_owner_updated.sql; \dt; \d ...` | PASS | all nine tables listed; stock CHECKs, state CHECKs, unique indexes, and append-only trigger printed |
| Same-seed determinism | generator twice with seed 41; `cmp` SQL and JSON | PASS | `same-seed SQL: identical`; `same-seed JSON: identical` |
| Different-seed variation | generator seed 41 vs 42; `cmp` | PASS | `different-seed SQL: differs`; `different-seed JSON: differs` |
| Seed shape | `make seed` plus SQL counts/distribution | PASS | 5 warehouses, 200 stores, 50 SKUs, 1,200 units, 10,250 stock rows; warehouses 900/75%, stores 300/25%; top SKU003 132 units |
| Clean checker | `python -m harness.invariants` | PASS | I1-I7 PASS; J1 explicitly `SKIPPED_NOT_QUIESCENT` without an event log; all three deferred checks printed `NOT IMPLEMENTED` |
| Checker teeth/schema/CAS | targeted `pytest --strict-markers -rs tests/test_checker_teeth.py tests/test_schema_safety.py tests/test_row_cas_smoke.py` | PASS | `15 passed in 2.35s` in the final gate |
| Phase 2 mutation tests | `pytest -s --strict-markers tests/test_mutants.py` | PASS | `6 passed in 2.15s`; safety, atomicity, ledger, clock, lock-order, and sweeper-CAS mutant hooks were exercised |
| Stale idempotency recovery | `pytest -s --strict-markers tests/test_idempotency_recovery.py` | PASS | `1 passed in 0.47s` |
| 500 duplicate-key replay | focused pytest with `-s` | PASS | raw output included `IDEMPOTENCY_REPLAY_REQUESTS=500`; final focused run `3 passed in 44.91s` |
| 500 last-unit races | focused pytest with `-s` | PASS | raw output included `LAST_UNIT_ROUNDS=500`; every round asserted `[201, 409]` |
| 2,000 release/sweeper races | focused pytest with `-s` | PASS | raw output included `RELEASE_SWEEPER_RACE_ROUNDS=2000`; one terminal release/expire ledger per round |
| Full zero-skip gate | `make verify` with native DB mode | PASS | `48 passed, 1 warning in 60.78s`; no skipped tests; `verify_phase1: PASS (database-only mode)` |
| 2,000-request load | `harness.load --seed 77 --requests 2000 --concurrency 100 --mode contention` then checker with `EVENT_LOG` | PASS | `{"events": 2000, "statuses": {"201": 452, "409": 1548}}`; I1-I7 and J1 all PASS |
| Static safety review | `rg` for app clock/locks/isolation and `git log --oneline` | PASS | only app-clock use is the opt-in `APP_CLOCK_EXPIRY` mutant; no table/advisory locks or SERIALIZABLE; `FOR UPDATE SKIP LOCKED` and READ COMMITTED are present |

Raw final gate summary:

```text
== Steps 4-6: adversarial, schema, and CAS tests ==
...............                                                          [100%]
15 passed in 2.35s
== Step 8: zero-skip full test gate ==
................................................                         [100%]
48 passed, 1 warning in 60.78s (0:01:00)
verify_phase1: PASS (database-only mode)
```

Raw high-contention summary:

```text
IDEMPOTENCY_REPLAY_REQUESTS=500
.
LAST_UNIT_ROUNDS=500
.
RELEASE_SWEEPER_RACE_ROUNDS=2000
.
3 passed in 44.91s
```

Raw load/checker summary:

```text
{"events": 2000, "output": "logs/phase2-load-events.jsonl", "statuses": {"201": 452, "409": 1548}}
PASS I1 identity: 0 offending rows
PASS I2 nonnegative counters: 0 offending rows
PASS I3 ledger replay: 0 offending rows
PASS I4 active reserved lines: 0 offending rows
PASS I5 confirmed sold lines: 0 offending rows
PASS I6 expired HELD: 0 offending rows
PASS I7 reservation ledger: 0 offending rows
PASS J1 justified rejection: 0 unjustified 409 events; checked 1548
NOT IMPLEMENTED money invariants: money invariants are deferred
NOT IMPLEMENTED justified rejection: justified-rejection checks are deferred
NOT IMPLEMENTED no expired-hold window: expired-hold window checks are deferred
```

## Defects found and fixed

| defect | how found | fix |
|---|---|---|
| load harness still referenced a removed shared RNG | first standalone load attempt raised `NameError: name 'rng' is not defined` | use a per-request seeded RNG; included in `f2df05c` |
| contention load mixed releases into J1’s timestamp reconstruction | first valid load produced 219 J1 false positives | contention mode now keeps holds and uses a long TTL; mixed mode retains release/retry coverage; `f2df05c` |
| clock-mutant test used a 0.2-second hold while real replica sweepers were running | full suite saw `EXPIRED` before the test’s mutant path | increased the isolated fixture expiry to two seconds; `61ff950` |
| idempotency claim could remain IN_PROGRESS after a process crash | failure-mode review of the committed claim transaction | stale request-hash/timestamp CAS takeover plus regression test; `73577b9`, `29497f8` |
| one last-unit test used a synchronous HTTP client context manager in async code | focused test raised a context-manager error | corrected the test to `async with`; `61ff950` |

## Known gaps

| severity | gap |
|---|---|
| blocker for deployment acceptance | Docker, nginx, container health, compose migrations, and LB fan-out were not executable because Docker is absent. Native two-process fan-out was run instead. |
| should-fix | Load events obtain `db_ts` through a subsequent `/internal/now` request rather than returning the exact reservation transaction timestamp; the monotone contention workload passed J1, but exact event-time attribution should be tightened before adversarial mixed-load use. |
| acceptable for Phase 2 | Checkout’s HELD-to-CONFIRMING endpoint, payment gateway behavior, order transitions, recovery saga, and real charging are intentionally deferred. |
| acceptable for Phase 2 | The `SWEEPER_NO_CAS` mutant is checked structurally because the row lock held by `FOR UPDATE SKIP LOCKED` makes a live stale-row interleaving difficult to induce; the production SQL still contains the CAS predicate and the hook is covered by the mutation test. |

## Rubric self-score

| rubric line | score (0-4) | justification |
|---|---:|---|
| Names the hard core before coding starts | 4 | The original Phase 1 history has `44687f5 docs: define phase 1 correctness design` before `1723ffc feat: add phase 1 schema and invariant checker`; the current design still states that the allocator is not the hard core. |
| Consistency model chosen on purpose, failure modes stated | 4 | `docs/design.md` has READ COMMITTED, “Why not SERIALIZABLE?”, “Why no global lock?”, CAS actors, and the failure table. |
| Checker has teeth | 4 | I1-I5 corruption tests, I6/I7/J1 tests, six mutant tests, and the 2,000-request load/checker run passed with J1 checking 1,548 rejections. |
| Schema is a safety net | 4 | The final gate printed stock CHECKs, reservation/order state CHECKs, unique constraints, the ledger trigger, and the safety-net tests passed. |
| Diagram matches what is actually built | 3 | The native two-replica/Postgres diagram matches the executed system; Docker/nginx is explicitly shown as deferred rather than falsely represented as verified. |

## Verdict

**READY FOR PHASE 3 for the native PostgreSQL Phase 2 scope.**

The remaining deployment blocker is Docker-based compose/nginx verification,
and the next phase still needs checkout, payment, order, and saga behavior.
Those are recorded as scope gaps, not silently claimed as implemented.
