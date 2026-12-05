# Omnichannel Inventory Reservation & Allocation

## Phase 2 implemented surface

Phase 2 adds a pure allocator, `POST/GET/DELETE /reservations`, PostgreSQL
idempotency, a database-time sweeper, a deterministic async load generator,
and checker checks I6, I7, I8, J1, and J2. The API is runnable as two identical native
Uvicorn processes; the Docker/nginx deployment remains the deferred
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

### Idempotency claim

```text
missing --insert CAS--> IN_PROGRESS --owner transaction--> DONE
                              |
                              +--stale owner/timestamp CAS--> IN_PROGRESS
                              |
                              +--retryable failure--> delete claim
same hash + DONE -------------------------------> stored response
different hash + any existing key -------------> 422
```

The owner token and five-second PostgreSQL-time stale threshold fence a slow
replica. The reservation's partial unique index on `idempotency_key` makes the
business write itself unique if the old owner reaches the insert after a
takeover.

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
  over a stale claim using a PostgreSQL-time request-hash/timestamp CAS. The
  stale threshold is five PostgreSQL seconds. The partial unique index on
  `reservations.idempotency_key` also fences a slow owner at the business row.
- Contention retries use ten fresh transactions before a final fresh decision
  attempt. A 409 is only the no-plan decision returned by that transaction.
- The contention load mode disables release and uses a long TTL so J1 can
  reconstruct monotone capacity at the recorded database timestamp. Mixed
  mode still exercises keep/release/retry behavior.
- A reservation response carries a ledger watermark plus the PostgreSQL
  transaction snapshot and xid. J1 replays visible ledger rows through that
  watermark and counts holds visible in the same snapshot; it does not call a
  later `/internal/now` endpoint.
- The sweeper CASes selected rows, then globally sorts all selected lines by
  `(sku,node)` before touching stock. This avoids a batch-expiry deadlock that
  line-sorting only within each reservation would leave possible.
- I6 is a quiescent-window check with a ten-second grace period. During active
  load it is explicitly reported as `SKIPPED_NOT_QUIESCENT` rather than
  silently passing. J2 reports API and sweeper runtime errors from the event
  log and replica logs.

## Mutation results

Each row below was a fresh native PostgreSQL run with two replicas. The healthy
control used the same seed and exited 0; the mutant checker exited 1.

| mutant | scenario / seed | catching result | time |
|---|---|---|---:|
| `SKIP_SAFETY_PREDICATE` | contention, 800 requests, seed 910 | I8 failed on 26 rows; J2 found 39 HTTP 500s | 4s |
| `NON_ATOMIC_RESERVE` | contention, 800 requests, seed 911 | I8 failed on 32 rows; J2 found 79 HTTP 500s | 4s |
| `SKIP_LEDGER_WRITE` | mixed, 800 requests, seed 912 | I3 failed on 31 rows and I7 on 470 reservations | 4s |
| `APP_CLOCK_EXPIRY` | TTL 1s, offset -3600s, 300 requests, seed 913 | I6 failed on 300 expired HELD rows | 12s |
| `UNSORTED_LOCK_ORDER` | opposite-line load, 800 requests, 200 concurrency, 50ms lock timeout, seed 917 | J2 failed on 659 HTTP 500s | 13s |
| `SWEEPER_SPLIT_TXN` | mixed, TTL 1s, 200 requests, 20 concurrency, 100ms delay, seed 915 | J2 failed on 7 sweeper/runtime errors | 10s |

`SWEEPER_NO_CAS` is an equivalent sweeper mutant for this schema: with
`FOR UPDATE SKIP LOCKED` held through the state and stock transaction, the row
lock already prevents a competing actor from changing the selected row before
the update. Its hook and source-level test remain present; the split-transaction
scenario is the end-to-end stale-selection test.

## Phase 3 implementation boundary

The native Phase 3 topology currently used for verification is:

```text
                         +----------------------+
client --HTTP--> 8001 --+                      |
                  8002 -+--> Postgres inventory +--> stock/ledger/saga state
                         |                      |
                         +--> 8003 mock payment +--> Postgres payment witness
```

The two application processes are identical and stateless. The mock payment
provider is a separate process and writes only to its independent append-only
witness database. Compose/nginx wiring remains deferred in this native-only
environment; no Phase 4 crash recovery, lease takeover, or reconciler is
included here.

### Allocator

`app/domain/allocator.py` is pure: it receives cart lines, node snapshots,
coordinates, and a deterministic search budget. For up to twelve lines it
solves the node coverage problem with exact subset dynamic programming using
lexicographic `(shipments, distance)` cost. Larger carts use deterministic
branch-and-bound seeded by greedy and report whether the budget proved
optimality. The only split exception is a line that no single node can fully
supply while aggregate capacity can satisfy it. The persisted plan includes
the chosen lines, the snapshot, rejected alternatives, and an optimality
certificate.

### Checkout saga

```text
START --CAS HELD->CONFIRMING [checkout actor]
  |
  v
PAYMENT_PENDING --provider charge(pay-<saga_id>)--> PAID
  |                                                   |
  | DECLINED                                         v
  +--> COMPENSATING --CAS CONFIRMING->RELEASED --> DONE
  |
  + UNKNOWN/timeout --> PAYMENT_UNKNOWN (reservation stays CONFIRMING)

PAID --> ALLOCATING --sorted stock CAS + COMMIT ledger--> ALLOCATED
ALLOCATED --> CONFIRMED --CAS reservation + order + saga terminal--> DONE

SWEEPER may CAS HELD->EXPIRED only. It cannot expire CONFIRMING.
Every saga DB write is conditioned on saga epoch 1 in this phase.
The epoch fences database writes only; it cannot fence an already-issued
external provider effect. Deterministic payment_ref plus provider idempotency
does that job.
```

### Phase 3 evidence captured so far

- The stock-sized reservation run used 1,800 units of demand and produced 829
  successful units; the offline per-SKU capacity optimum for the same carts was
  829, so the measured gap was zero. J1 and I1-I7 passed on that event log.
- The 5,000-request reserve-then-checkout run produced 944 CONFIRMED, 190
  PAYMENT_DECLINED, and 86 PAYMENT_UNKNOWN orders. The first checker run found
  a real I7 formula defect for confirmed COMMIT rows; I7 was corrected to
  replay `RESERVE + COMMIT` as `(-qty, 0, +qty)`, and the rerun passed I1-I7,
  J1, J2, M1-M3, O1-O2, and A1.
- The 2,000-round confirm/sweeper race produced balanced results:
  `CONFIRM_WINS=1000 SWEEP_WINS=1000`.
- The allocation benchmark used 2,000 carts; DP strictly beat greedy on
  shipments for 704 carts (42.08%) and on distance for 605 carts (36.16%).

### Phase 3 mutation results

The end-to-end runner is `scripts/verify_phase3_mutants.sh`. Each mutant was
run against fresh seeded native Postgres state, with both application replicas
restarted under the mutation environment. Healthy controls using the same
scenario seeds exited 0. Detection is reported only when a named checker
failed.

| mutant | scenario / seed | named checker failure | detection |
|---|---|---|---:|
| `RANDOM_PAYMENT_REF` | checkout until confirmed / 3001 | M3 deterministic payment ref | 2s |
| `DOUBLE_COMPENSATE` | checkout until declined / 3002 | I3, I4, I7, O1 | 1s |
| `SKIP_COMMIT_LEDGER` | checkout until confirmed / 3003 | I3, I7, O1 | 2s |
| `SWEEP_CONFIRMING` | payment unknown then forced expiry / 3004 | O1 order stock/state | 1s |
| `NO_EPOCH_CHECK` | checkout / 3005 | survives as expected; no Phase 3 takeover actor exists | pending Phase 4 zombie test |

The healthy controls for seeds 3001–3004 all printed PASS for I1-I8,
M1-M3, O1-O2, and A1. `SWEEPER_NO_CAS` remains documented as equivalent to
the split-transaction stale-selection mutant: with the lock held in the
healthy transaction, the row lock itself prevents the competing state change;
the meaningful Phase 3 stale-selection defect is therefore represented by
`SWEEPER_SPLIT_TXN`.

### Phase 3 decisions

- The test-only checkout delay is exposed through `X-Test-Checkout-Delay` only
  when `ENABLE_TEST_ENDPOINTS=1`; normal clients cannot request it.
- A slow checkout owner records its order UUID in `idempotency.resource_id`
  immediately after START, so a waiter can identify the same business write.
  The test delay used for replay remains below the five-second stale-owner
  threshold; stale takeover and zombie fencing remain Phase 4 work.
