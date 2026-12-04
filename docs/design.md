# Phase 1 design: Omnichannel Inventory Reservation & Allocation

## Phase 1 implemented surface

This phase now boots a PostgreSQL 16 schema from
`app/migrations/001_init.sql`, exposes two identical FastAPI replicas behind
nginx on port 8080, and includes a health endpoint that returns the serving
replica id. The `mock-payment` container is a deliberately minimal stub with
its own health endpoint. The async database module creates READ COMMITTED
transactions and exposes PostgreSQL `now()`; no business operation has been
implemented yet.

Migration `002_idempotency_owner_updated.sql` adds the idempotency owner and
updated-at fields without editing the committed initial migration. `make
verify` supports a native-PostgreSQL DB-only mode; Docker deployment checks are
reported as deferred when Docker is unavailable.

The deterministic generator writes a seed SQL file and a JSON workload world.
The v1 checker connects to PostgreSQL and runs I1-I5, printing PASS/FAIL with
offending-row details. Money, justified-rejection, and expired-window checks
remain explicit TODO stubs.

## 1. Problem and the HARD CORE

This service reserves and allocates inventory across five warehouses and 200
stores while several identical replicas receive requests concurrently. The
hard core is the set of properties that must survive races, process crashes,
retries, paused (zombie) replicas, payment uncertainty, and database
connection loss:

- never oversell;
- never leak a hold;
- never double-charge.

The allocator is **not** the hard core. Allocation is a pure planning problem
that can be tested independently and can be improved or replaced. Correctness
comes from PostgreSQL row-level compare-and-set updates, stock ledger writes in
the same transaction, deterministic payment references, idempotent external
effects, and fencing epochs for database writes.

## 2. Consistency model

The database runs at READ COMMITTED. Every contended mutation is a single-row
conditional `UPDATE`: its predicate is evaluated after PostgreSQL waits for the
latest committed version of that row. A zero-row update means that this actor
lost the race and must not perform the associated state transition or stock
change. Multi-row stock mutations acquire rows in sorted `(sku, node)` order.

The service never uses the application clock for an expiry or lease decision;
comparisons use PostgreSQL `now()`. Each stock mutation updates its stock row
and appends its `stock_ledger` record in the same transaction. The ledger is
append-only, with a trigger rejecting UPDATE and DELETE.

### Why not SERIALIZABLE?

SERIALIZABLE is not the correctness mechanism here. It turns ordinary
contention into transaction-abort/retry behavior, which complicates sagas and
external payment effects without replacing the explicit state-machine fences.
The required single-row compare-and-set predicates already express the exact
conflict being protected and are re-evaluated under READ COMMITTED. Keeping
the isolation level at READ COMMITTED makes retries bounded and observable;
the application never treats a serialization retry as permission to repeat a
charge.

### Why no global lock?

A global or advisory lock would serialize unrelated SKUs and nodes, create a
single throughput and availability bottleneck, and fail to fence a paused
replica that still holds stale in-process state. PostgreSQL row versions are
the coordination point: each actor competes on the specific reservation,
order, saga, or stock row it is changing. Replicas remain stateless and
identical.

## 3. State machines

`CAS` below means a conditional database update; `TX` means the transition
and any stock ledger write happen in one transaction.

### Reservation

```text
create (TX) -> HELD --checkout API (CAS)--> CONFIRMING
                |                              |
                | sweeper (CAS, now)            | payment/recovery (CAS)
                v                              v
             EXPIRED                       CONFIRMED
                                               |
                                               | release (CAS)
                                               v
                                            RELEASED

CONFIRMING --declined/permanent failure (CAS)--> RELEASED
```

- `HELD -> CONFIRMING`: checkout API only, CAS on `state=HELD` and an
  unexpired PostgreSQL `now()`; this makes the reservation immune to the
  sweeper.
- `HELD -> EXPIRED`: sweeper only, CAS on `state=HELD` and `expires_at <= now()`;
  the reserved units are returned in the same transaction.
- `CONFIRMING -> CONFIRMED`: payment/recovery saga only, CAS fenced by saga
  epoch; the units become sold in the same transaction.
- `CONFIRMING -> RELEASED`: saga only, CAS after a declined or permanently
  failed payment; the units are returned in the same transaction.
- `CONFIRMED -> RELEASED`: reconciliation/manual repair only, and only when a
  later business rule explicitly permits a compensating return; not used by
  the normal checkout path.

### Order

```text
PENDING --payment success (CAS)-----------------> PAID
   |                                                |
   | payment timeout (CAS)                          | allocate (CAS)
   v                                                v
PAYMENT_UNKNOWN --late answer (CAS)------------> ALLOCATED
   |                                                |
   | decline (CAS)                                  | finalize (CAS)
   v                                                v
PAYMENT_DECLINED                                CONFIRMED

PENDING or PAYMENT_UNKNOWN --unrecoverable saga failure (CAS)--> FAILED
```

- `PENDING -> PAID`, `PENDING -> PAYMENT_UNKNOWN`, and `PENDING ->
  PAYMENT_DECLINED`: payment step, CAS fenced by the saga epoch.
- `PAYMENT_UNKNOWN -> PAID` or `PAYMENT_UNKNOWN -> PAYMENT_DECLINED`: recovery
  worker after the idempotent payment result is known, CAS fenced by the
  current epoch.
- `PAID -> ALLOCATED`: allocation worker, CAS; the plan is already represented
  by node-level reservation lines.
- `ALLOCATED -> CONFIRMED`: saga finalization, CAS and `TX` with the
  reservation's `CONFIRMING -> CONFIRMED` transition.
- Any unrecoverable saga error may CAS to `FAILED`; this path must compensate
  inventory before exposing a terminal failure.

### Saga steps

```text
CLAIM_RESERVATION --CAS--> CHARGE --external idempotent effect-->
PERSIST_PAYMENT --CAS--> ALLOCATE --CAS--> FINALIZE --CAS--> DONE
       |                         |                         |
       +--timeout--------------> PAYMENT_UNKNOWN           +--failure--> RELEASE
```

The saga row is claimed with `FOR UPDATE SKIP LOCKED`, a lease, owner, and an
incremented epoch. The epoch fences database writes by an old owner. It does
not fence an external payment provider; the deterministic payment reference
derived from the saga id and the provider's idempotent `charge()` do that.
Both replicas run the sweeper, recovery, and reconciler workers.

## 4. Failure table

| failure | detection | recovery | invariant protected |
|---|---|---|---|
| replica crash before saga claim | lease remains absent or expires | another worker claims with `FOR UPDATE SKIP LOCKED` | no work is assumed complete without a committed row change |
| replica crash after `HELD -> CONFIRMING` | saga/order is still non-terminal | recovery claims the saga and resumes using the same payment ref | a checkout-started hold is not swept or leaked |
| replica crash during charge | lease expiry; payment may be unknown | recovery calls idempotent `charge()` with the deterministic ref | no double-charge |
| replica crash after payment success before DB write | order remains `PENDING` or `PAYMENT_UNKNOWN` | recovery asks payment stub by payment ref, then CASes the order | payment result is not lost and stock is not guessed |
| replica crash during allocation/finalize | stale lease or unfinished saga step | a new epoch retries the guarded CAS/transaction | no partial stock transition or oversell |
| crash during recovery | recovery lease expires | another worker claims the saga with a higher epoch | at-most-one current DB writer; idempotent external effect |
| zombie replica paused past lease | lease owner and `lease_until` are stale | another worker claims a higher epoch; stale writes fail epoch predicate | stale worker cannot mutate DB state |
| clock skew | never trusted for decisions | PostgreSQL `now()` evaluates expiry and leases | consistent expiry and lease behavior |
| DB connection loss | transaction error/connection health check | retry from the persisted saga step; unknown commit is reconciled by ref/idempotency key | no inferred success from a broken connection |
| payment timeout | provider call deadline | persist `PAYMENT_UNKNOWN`, extend expiry, and let recovery query by ref | hold remains protected while payment outcome is unknown |
| late payment answer | answer arrives after timeout | recovery reconciles by deterministic payment ref and current epoch | no double-charge or stale DB write |
| lost payment reply | local timeout with no response | recovery queries the provider stub by ref | committed provider result is eventually reflected once |
| duplicate request | idempotency key and request hash | replay stored response; reject same key with a different hash | one reservation/order side effect per request |
| sweeper-vs-confirm race | zero-row CAS result on one actor | winner's transaction owns the only state transition; loser reloads state | no leaked hold and no confirmed hold being expired |

## 5. Critical decision: node-level holds

Holds exist at **node** level, not just SKU level. A reservation line always
names `(sku, node, qty)`, because the per-node identity is required to make
the stock invariant and the ledger replayable. The trade-off is intentional:
the plan may become suboptimal while the cart waits. A later allocator may
prefer a different plan for a new cart, but it cannot silently move an
existing hold without an explicit compensating transaction.

## 6. Cut list

| cut from Phase 1 | risk that remains |
|---|---|
| UI | clients must implement cart/checkout interaction and display expiry or payment-unknown states correctly |
| authentication and authorization | any caller able to reach the API is trusted; tenant/user isolation is not provided |
| real payment gateway | provider-specific outages, settlement semantics, and fraud handling are not covered by the stub |
| multi-region deployment | network partitions, regional failover, and cross-region ordering are out of scope |
| per-line quantity splitting beyond fallback | the initial planner may reject feasible multi-node splits or produce a less optimal plan |
| plan re-optimisation after hold | an existing cart can wait on a suboptimal node plan until expiry |
| hot-SKU sharding | one stock row remains a contention hotspot for a very popular SKU/node |

## 7. Decisions
