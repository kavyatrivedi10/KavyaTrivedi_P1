# Design

## 1. The hard core

The hard core is simple to state: never oversell stock, never leak a hold,
never double-charge, and keep those promises through concurrency and crashes.
That must work without a global lock. Payment can be unknown, so recovery must
also be safe. Allocation is a set-cover choice; it is not the hard core. The
saga persists enough state for another replica to resume it.

## 2. Components

```text
client -> nginx:8080 -> app1/app2
                         |  each has API + sweeper + recovery + reconciler
                         +-> PostgreSQL inventory (row CAS, ledger)
                         +-> mock provider -> PostgreSQL payment witness
```

The native supervisor runs the same topology on ports 8001, 8002, and 8003.
Compose runs PostgreSQL 16, the migration/seed job, two identical app
replicas, the mock payment provider, and nginx. This topology was booted and
health-checked locally with Docker Desktop; the one-shot migration/seed job
exits successfully before the application services start.

## 3. Data model and constraints

`stock(sku,node)` stores `initial`, `available`, `reserved`, `sold`, and
`safety`. Checks enforce non-negative counters and
`available + reserved + sold = initial`. `reservations` stores the state,
expiry, idempotency key, and plan; `reservation_lines` stores node-level
quantities. `orders` has unique reservation and payment references.
`sagas` has a unique order, step, epoch, owner, lease, and attempts.
`idempotency` stores the request hash, owner, status, and response. Every stock
change appends to `stock_ledger` in the same transaction; a trigger rejects
ledger UPDATE and DELETE. `saga_events` is the append-only timeline.

## 4. Consistency model

Transactions use READ COMMITTED. A contended change is a single-row
conditional UPDATE, so PostgreSQL re-evaluates its predicate after a lock wait.
Stock rows are touched in sorted `(sku,node)` order. Expiry uses PostgreSQL
`now()`, never the application clock. Epoch predicates fence stale saga
writers. I do not use SERIALIZABLE because explicit CAS predicates avoid
serialization aborts and are easier to retry around external payment effects;
I do not use a global lock because it serializes unrelated inventory and does
not fence a paused replica.

## 5. Failure modes

| failure | handling |
|---|---|
| crash before or after a saga step | committed state and events remain; a worker claims the expired lease and resumes the persisted step |
| zombie replica | a later epoch wins the CAS; stale DB writes affect zero rows |
| payment unknown or late charge | keep `CONFIRMING`/`PAYMENT_UNKNOWN`; query the deterministic reference; cancel before releasing stock |
| duplicate request | request hash plus idempotency owner; DONE replays the stored response; a unique business key prevents two reservations |
| sweeper vs confirm | only HELD can expire; the state CAS winner owns the stock transition |
| clock skew | expiry compares with database `now()` |
| DB partition | transactions fail or lease out; another replica takes over after the lease |

## 6. Saga recovery

The database persists order state, payment reference, saga step, epoch, owner,
lease, attempts, next check, and event history. Recovery workers on both
replicas use `FOR UPDATE SKIP LOCKED`, increment the epoch, and resume the
step. The reconciler handles PAYMENT_UNKNOWN with persisted backoff. The
provider is protected by deterministic payment references and idempotent
charge behavior; fencing protects database writes, not external effects.

## 7. Left out and remaining risk

UI remains a client-state risk. Auth is absent, so callers are trusted. The
provider is a deterministic mock, not a real gateway. Multi-region and
Postgres failover are unverified. Quantity splitting beyond the fallback can
reject a feasible plan. A held plan is not re-optimised. Hot-SKU sharding is
cut, so one stock row can remain a hotspot. The dashboard and scripted demo
are also cut in the reduced final pass.

## 8. Decisions

Compose uses a one-shot migration/seed service and explicit `app_rw`,
`provider_rw`, and `checker_ro` roles. Test-only routes, failpoints, and
mutants require `TEST_MODE=1`; default compose services do not set it.
Reservation DELETE and every other mutating test/admin route still require an
`Idempotency-Key`; the release operation itself remains a database
compare-and-set. The nginx container healthcheck targets `127.0.0.1` because
the Alpine image may resolve `localhost` to IPv6 while nginx is listening on
the IPv4 loopback. The runtime image declares `httpx` explicitly because the
payment client is imported by the application process. Checkout claims the
reservation CAS before inserting the order, so two checkouts for one hold
produce one winner and one conflict rather than a uniqueness-error response.
The panel restarts an existing container and reloads nginx after a container-IP
change; it does not rerun the migration/seed job during a kill test.
