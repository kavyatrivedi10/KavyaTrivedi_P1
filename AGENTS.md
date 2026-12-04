# Engineering contract

STACK: Python 3.12, FastAPI, psycopg3 (async, psycopg_pool), Postgres 16,
nginx, docker compose, pytest. No ORM. Raw SQL in small functions.

PRINCIPLES
1. Replicas are stateless and identical. Postgres is the only coordination
   point. Coordination is by row-level conditional UPDATE (compare-and-set).
   Never use table locks, advisory global locks, or in-process locks for
   correctness.
2. Isolation is READ COMMITTED. Every contended operation is a single-row
   conditional UPDATE whose predicate is re-evaluated on the latest committed
   row. Do not use SERIALIZABLE.
3. All time comparisons use Postgres now(), never the application clock.
4. Every stock change writes an append-only stock_ledger row in the SAME
   transaction. Stock rows are updated in sorted (sku,node) order to avoid
   deadlocks.
5. Per (sku,node): available + reserved + sold = initial, enforced by CHECK
   constraints. Safety stock is respected for online reservations.
6. Reservation states: HELD, CONFIRMING, CONFIRMED, RELEASED, EXPIRED.
   The sweeper only expires HELD. Once checkout begins, the reservation moves
   HELD->CONFIRMING via compare-and-set, which makes it immune to the sweeper.
   PAYMENT_UNKNOWN keeps the reservation in CONFIRMING with an extended expiry.
7. The payment reference is deterministic from the saga id. Fencing epochs
   protect DB writes only; external effects are protected by the deterministic
   payment ref plus idempotent charge().
8. The allocator (app/domain/allocator.py) is a pure module: no I/O, no clock.
9. Background workers (sweeper, recovery, reconciler) run on BOTH replicas
   and use FOR UPDATE SKIP LOCKED.
10. Failpoints: app/infra/failpoints.py exposes fp("name"). When env
    FAILPOINT=name is set, the process os._exit(137)s at that point. When
    FAILPOINT_MODE=pause it SIGSTOPs itself instead (for zombie tests).
11. Mutants: app/infra/mutants.py exposes mutant("NAME") -> bool, read from
    env MUTANTS=comma,separated. Used ONLY for mutation-testing the checker.
    The default build must have zero behavioural difference.

LAYOUT
app/api, app/domain, app/infra, app/workers, app/migrations, tests/,
harness/ (generator, load, chaos, invariants, alloc_bench, mock_payment),
docs/design.md, README.md, docker-compose.yml

WORKFLOW RULES
- Commit after every logical unit with a meaningful message (feat:, test:, docs:).
- Every PR-sized change includes tests. Tests must try to break the design,
  not just exercise the happy path.
- Keep module surfaces small. No dead abstractions. No speculative code.
- At the end of each task, update docs/design.md so it matches what was built
  (the architecture diagram must match reality).
- If a requirement is ambiguous, pick the simplest option that preserves the
  invariants, and record the decision in docs/design.md under "Decisions".
