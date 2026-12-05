# Phase 4 close-out evaluation

This is an evidence record for the native PostgreSQL 16 run on 2026-12-05.
Docker was unavailable, so compose/nginx deployment checks are deferred. No
Phase 5 work was started.

## 1. Check matrix

| check | command | result | raw evidence |
|---|---|---|---|
| Step 0a confirm/sweeper | `python -m harness.phase4_closeout --rounds 2000 --seed 8810` | PASS | `CONFIRM_WINS=1452 SWEEP_WINS=548 EXACTLY_ONE_TERMINAL_LEDGER=2000`; one barrier and PostgreSQL CAS decided every winner. |
| Step 0b release/sweeper | same command | PASS | `RELEASE_WINS=1204 EXPIRE_WINS=796 EXACTLY_ONE_TERMINAL_LEDGER=2000`. |
| Step 0c mutation table | Phase 2/3 matrix plus zombie/chaos runs | PASS | Named failures are recorded in `docs/design.md` under “Mutation results”; all listed mutants were killed. |
| Step 0d slow owner | closeout harness, seed 8810 | PASS | Both bodies contained reservation `633b92f1-4284-40d5-83e3-b72a935bf71b`. |
| Step 0e payment witness | `psql inventory_payments`, trigger and ACL queries | PASS | Separate DB; append-only trigger; compose role `inventory` had CONNECT/INSERT/UPDATE/DELETE all `f`. Native verification used owner `animesh`, recorded separately. |
| Step 0f allocator report | `python -m harness.alloc_bench --seed 2026 --carts 2000 --output docs/alloc_report.md` | PASS | Standard set-cover greedy; DP proved 100.00% of 944 brute-force samples; DP p50/p95/p99 `5.459/11.419/15.565ms`, greedy `12.634/27.442/37.731ms`. |
| Step 0g 5,000 checkout attempts | `harness.load --requests 5000 --concurrency 100 --mode checkout` | PASS | `events=10000`, `checkout_statuses={200:4733,202:267}`. SQL: `CONFIRMED 4107`, `FAILED 133`, `PAYMENT_DECLINED 760`; event-log checker all PASS. |
| Step 0h clean rebuild | drop/recreate both DBs, then `make verify` | PASS | Final run: `15 passed in 1.03s`; `86 passed, 1 warning in 213.01s`; `verify_phase1: PASS (database-only mode)`. |
| H1 recovery crash | `python -m harness.phase4_tasks --task h1 --count 200 --seed 9100` | PASS | `H1_ITERATIONS=200 RECOVERY_CRASH_EXIT_137=200 H1_CONVERGED=200`. |
| H3 recovery race | `python -m harness.phase4_tasks --task h3 --count 500 --seed 9200` | PASS | `H3_ROUNDS=500 H3_EXACTLY_ONE_TAKEN_OVER=500`. |
| H4 survivor/restarted replay | `python -m harness.phase4_tasks --task h4 --seed 9304` | PASS | Both bodies returned order `b92ec88a-9e54-4f13-8001-cff267146123`, status 200, `CONFIRMED`. |
| H6 reconciler vs zombie | `python -m harness.zombie --point after_payment --payment-mode charge_then_timeout --seed 9306` | PASS | `provider_rows_for_ref=[1,1]`, `takeover_converged=true`, final `FAILED/DONE`, checker 0. |
| H7 late-charge race | `python -m harness.phase4_tasks --task h7 --seed 9307` | PASS | `FINAL_STATE=[FAILED,RELEASED,DONE]`; late charge `DECLINED`. |
| H8 clock skew | `python -m harness.phase4_tasks --task h8 --seed 9308` | PASS | Healthy `+120/-120` both `EXPIRED`; `APP_CLOCK_EXPIRY` checker exit 1 with `FAIL I6`. |
| DB partition | `python -m harness.partition --seed 9400` | PASS | Proxy `OK blackhole`, `OK heal`; stale app1 409, final `CONFIRMED/CONFIRMED`, epoch 2, checker 0. |
| scaled leak | `python -m harness.leakcheck --duration 60 --seed 9600` | PASS | `LEAKCHECK_REQUESTS=431 RESTARTS=91 WAIT_SECONDS=6`; all safety/ledger/payment/order/saga checks PASS. |
| unscaled leak | `RESERVATION_TTL_SECONDS=300 MAX_UNKNOWN_SECONDS=900 python -m harness.leakcheck --duration 1 --seed 9700` | PASS | `LEAKCHECK_REQUESTS=10 RESTARTS=1 WAIT_SECONDS=1202`; all executed checks PASS. |
| adversarial provider modes | `python -m harness.payment_adversarial --requests 1000 --concurrency 100 --seed 10000 --kill-mode lost_reply` | PASS | All five checker exits 0 at 30s settle; lost-reply kill reported `killed_midway=true`. |
| Docker compose/nginx | `docker compose up --build -d` | NOT RUN: Docker unavailable | Docker is not installed on this machine; no Docker claim is made. |

Settled adversarial order-state output:

```text
normal              CONFIRMED=639 FAILED=16 PAYMENT_UNKNOWN=0 PAYMENT_DECLINED=136 checker=0
charge_then_timeout CONFIRMED=561 FAILED=123 PAYMENT_UNKNOWN=0 PAYMENT_DECLINED=0 checker=0
late_answer         CONFIRMED=650 FAILED=25 PAYMENT_UNKNOWN=0 PAYMENT_DECLINED=119 checker=0
flapping            CONFIRMED=599 FAILED=123 PAYMENT_UNKNOWN=0 PAYMENT_DECLINED=0 checker=0
lost_reply + kill   CONFIRMED=550 FAILED=123 PAYMENT_UNKNOWN=0 PAYMENT_DECLINED=0 checker=0
```

The first charge-then-timeout run at 15 seconds left two `ALLOCATED/PAID`
rows (`O2`). The same 1,000-request mode rerun at 30 seconds passed. The
reason is reconciler exponential backoff: due checks use
`LEAST(60, 2^(attempts+1))` seconds.

## 2. Defects found and fixed

| defect | finding | fix type and commit |
|---|---|---|
| greedy baseline selected per line instead of standard set-cover | allocator benchmark review | code fix plus regression test, `81b9af0` |
| closeout race used a background HTTP sweeper and could get two false losers | 100-round direct CAS run | test harness fix, `c8513d9` |
| release race result check was outside its loop | 100-round output counted one row | test harness indentation fix, `c8513d9` |
| TCP proxy control callback omitted `state` | control smoke test raised `TypeError` | test harness fix, `c8513d9` |
| H1 reran recovery before the crashed lease expired | first run converged only 70/200 | test harness now advances lease with PostgreSQL `now()`, `73b6f68` |
| verifier’s 3-second TTL expired the 500-request fan-in | full gate produced 409s | verification default raised to 300 seconds, `10d343e` |
| expiry test assumed the old 3-second verifier TTL | full gate held one reservation | test sets `expires_at` with PostgreSQL time, `7c55b8d` |
| adversarial output omitted zero-valued states | closeout review | test reporting fix, `345d2b6`, `8a47bd4` |

The TTL changes did not weaken expiry: the expiry test explicitly places the
row past the database-time boundary, while the checkout fan-in gets enough
time to exercise idempotency rather than an unrelated TTL.

## 3. Code-review evidence

The final clean verification printed these lock-only worker lines and no
forbidden-lock matches:

```text
app/workers/sweeper.py:31: FOR UPDATE SKIP LOCKED
app/workers/recovery.py:42: FOR UPDATE SKIP LOCKED
app/workers/reconciler.py:31: FOR UPDATE OF o SKIP LOCKED
```

The static search for `datetime.now`, `time.time`, `LOCK TABLE`,
`pg_advisory`, and `SERIALIZABLE` returned no matches under `app/`.
`git log --oneline` shows `44687f5 docs: define phase 1 correctness design`
before `1723ffc feat: add phase 1 schema and invariant checker`.

## 4. Known gaps and severity

| severity | gap |
|---|---|
| acceptable deployment gap | Docker Compose boot, nginx round-robin, and container logs were not runnable. |
| acceptable scope cut | The payment provider is still the deterministic mock. |
| acceptable scope cut | Multi-region, UI/auth, hot-SKU sharding, and post-hold plan re-optimisation remain out of scope. |

No native correctness blocker remains from the requested Phase 4 checks. The
Docker gap is a deployment-verification gap, not a native correctness blocker.

## 5. Rubric self-score

| rubric | score | justification |
|---|---:|---|
| Crash recovery and fencing | 4/4 | H1 200/200, H3 500/500, H4 replay, partition takeover, and failpoint/zombie evidence passed. |
| PAYMENT_UNKNOWN and late-charge safety | 4/4 | H6/H7, five provider modes, 5,000-checkout run, and witness invariants passed. |
| Checker/mutation teeth | 4/4 | Phase 2/3/4 tables name the invariant that killed each tested mutant. |
| Race and leak evidence | 4/4 | 2,000-round races, 200/500 recovery scale, scaled leak, and real 1,202-second wait passed. |
| Architecture/design matches build | 4/4 | `docs/design.md` matches both workers, PostgreSQL CAS, witness DB, TCP proxy, and deferred Docker boundary. |

## 6. Verdict

**READY FOR PHASE 5 — native correctness.**

Do not start Phase 5 from this document; this is only the close-out result.
Docker/Compose/nginx deployment verification remains before deployment, but it
is not a native Phase 4 correctness blocker.
