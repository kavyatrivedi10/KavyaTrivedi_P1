# Omnichannel Inventory Reservation & Allocation

## Phase 2 implemented surface

Phase 2 adds a pure allocator, `POST/GET/DELETE /reservations`, PostgreSQL
idempotency, a database-time sweeper, a deterministic async load generator,
and checker checks I6, I7, and J1. The API is runnable as two identical native
Uvicorn processes; the Docker/nginx deployment remains the Phase 1 deferred
boundary in this environment. No checkout, payment, or order saga business
logic is implemented yet.

```text
HTTP clients / load harness
          |
          +--> replica-8001 (FastAPI + sweeper) --+
          |                                       |
          +--> replica-8002 (FastAPI + sweeper) --+--> PostgreSQL 16
                                                  |
                         pure allocator <---------+ (snapshot only)
```

## 1. Problem and the HARD CORE

The service reserves inventory across five warehouses and 200 stores while
identical replicas receive requests concurrently. The hard core is plain:
never oversell, never leak a hold, and never double-charge under concurrency
and crashes. Phase 2 implements the first two; payment and charging are
deferred to a later phase.

The allocator is **not** the hard core. It is a deterministic, pure planning
module. Correctness comes from PostgreSQL row-level compare-and-set updates,
same-transaction stock ledger writes, deterministic state transitions, and
idempotency at the request boundary.

## 2. Consistency model

The database uses READ COMMITTED. Every contended mutation is a single-row
conditional `UPDATE`; PostgreSQL re-evaluates its predicate after waiting for
the latest committed row. A zero-row update means the actor lost the race.
Stock rows are touched in sorted `(sku, node)` order. Reservation creation,
release, and expiry write their stock ledger rows in the same transaction.

### Why not SERIALIZABLE?

SERIALIZABLE would turn ordinary inventory contention into transaction-abort
and retry behavior without replacing the explicit state fences. It also makes
it harder to reason about retries around external effects. The row CAS
predicates state the exact conflict being protected and are sufficient under
READ COMMITTED, so the service does not use SERIALIZABLE.

### Why no global lock?

A table or advisory global lock would serialize unrelated SKUs and nodes,
create a throughput bottleneck, and would not fence a paused replica holding
stale in-process state. PostgreSQL row versions are the only coordination
point; replicas remain stateless and identical.

## 3. State machines

`CAS` means a conditional database update. `TX` means the state and stock
ledger effects commit together.

### Reservation

```text
create (TX) -> HELD --checkout actor (CAS)--> CONFIRMING
                |                               |
                | sweeper (CAS, now)            | payment/recovery actor (CAS)
                v                               v
             EXPIRED                         CONFIRMED
                                                 |
                                                 | release actor (CAS)
                                                 v
                                              RELEASED

CONFIRMING --payment decline/failure actor (CAS)--> RELEASED
```

- `HELD -> EXPIRED` is sweeper-only, requires `state='HELD'` and
  `expires_at <= now()`, and releases stock in the same transaction.
- `HELD -> CONFIRMING` is checkout-only and makes a hold immune to the
  sweeper. The endpoint is reserved for the next phase.
- `DELETE /reservations/{id}` performs the HELD-to-RELEASED CAS. Repeated
  release is idempotent; CONFIRMING and CONFIRMED return 409.
- CONFIRMING and payment transitions are documented for the saga phase and
  are not exposed by this phase.

### Order

```text
PENDING --payment success (CAS)--> PAID --allocate (CAS)--> ALLOCATED
   |                                  |                         |
   | timeout (CAS)                    | failure (CAS)           | finalize (CAS)
   v                                  v                         v
PAYMENT_UNKNOWN --late answer--> PAID                    CONFIRMED
   |
   +--decline (CAS)--> PAYMENT_DECLINED
PENDING or PAYMENT_UNKNOWN --unrecoverable failure (CAS)--> FAILED
```

Payment and order rows exist in the schema, but their actors belong to the
next phase.

### Saga steps

```text
CLAIM_RESERVATION --CAS--> CHARGE --idempotent external effect-->
PERSIST_PAYMENT --CAS--> ALLOCATE --CAS--> FINALIZE --CAS--> DONE
       |                         |                         |
       +--timeout--------------> PAYMENT_UNKNOWN           +--failure--> RELEASE
```

The saga claim uses a lease, owner, epoch, attempts, and
`FOR UPDATE SKIP LOCKED`. Epochs fence database writes only. External effects
will use a payment reference derived deterministically from the saga id and an
idempotent `charge()` call.

## 4. Failure table

| failure | detection | recovery | invariant protected |
|---|---|---|---|
| replica crash before reservation commit | client retry or missing committed idempotency row | retry claims the key and reruns the transaction | no partial hold is exposed |
| replica crash after reservation stock update | transaction rollback or committed DONE response | replay the stored response; ledger and counters were atomic | no half-hold or ledger mismatch |
| crash during recovery | connection error or expired future worker lease | another worker claims with `SKIP LOCKED` | one current DB writer |
| zombie replica paused past lease | stale owner/lease | higher epoch fences stale DB writes | stale worker cannot overwrite current state |
| clock skew | never trusted for expiry | every expiry predicate uses PostgreSQL `now()` | consistent hold windows |
| DB connection loss | transaction exception or unknown commit | retry by idempotency key and replay/reconcile | no duplicate hold |
| payment timeout/late answer/lost reply | provider deadline or absent response | keep CONFIRMING/PAYMENT_UNKNOWN and recover by deterministic ref | no double-charge or premature release |
| duplicate request | primary-key idempotency claim and request hash | replay DONE; reject hash mismatch | one reservation side effect |
| sweeper-vs-release race | one CAS returns zero rows | winner owns the stock transition; loser reloads state | no leaked or double-released hold |
| sweeper-vs-confirm race | state CAS result | only HELD may expire; CONFIRMING is immune | no confirmed hold is expired |

## 5. Critical decision: node-level holds

Holds exist at **NODE** level. Every reservation line names `(sku, node,
qty)`, matching the per-node stock identity and making ledger replay exact.
The trade-off is that a plan may become suboptimal while the cart waits. The
existing hold is not silently re-optimised; moving it requires a compensating
transaction.

## 6. Cut list

| cut | risk that remains |
|---|---|
| UI | clients must display expiry, rejection, and later payment-unknown states |
| authentication/authorization | any reachable caller is trusted; tenant isolation is absent |
| real gateway | provider outages, settlement, fraud, and refund semantics are untested |
| multi-region | partitions and cross-region ordering are out of scope |
| per-line quantity splitting beyond fallback | the planner may reject a feasible split or be suboptimal |
| plan re-optimisation after hold | a waiting cart can remain on an inferior node plan |
| hot-SKU sharding | one `(sku,node)` row can remain a contention hotspot |

## 7. Decisions

- Idempotency claims are committed separately before the business transaction;
  the owner writes the final response in the same transaction as reservation
  effects, retryable failures delete the claim, and a later request can take
  over a stale claim using a PostgreSQL-time request-hash/timestamp CAS.
- Contention retries are bounded at three attempts, then persist a 409
  response. This keeps an overloaded request from spinning forever.
- The contention load mode disables release and uses a long TTL so J1 can
  reconstruct monotone capacity at the recorded database timestamp. Mixed
  mode still exercises keep/release/retry behavior.
- I6 is a quiescent-window check with a ten-second grace period. During active
  load it is explicitly reported as `SKIPPED_NOT_QUIESCENT` rather than
  silently passing.
