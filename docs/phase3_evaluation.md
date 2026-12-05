# Phase 3 evaluation

## Scope

Phase 3 was verified against native PostgreSQL 16 with two identical Uvicorn
replicas on ports 8001/8002 and an independent mock-payment process on 8003.
Docker, nginx, and compose deployment checks remain deferred because Docker is
not available. Phase 4 crash recovery, lease takeover, and reconciliation were
not implemented.

## Evidence table

| check | command run | result | evidence |
|---|---|---|---|
| Native boot | `./scripts/run_replicas.sh start` plus health probes | PASS | `replica-8001`, `replica-8002`, and payment `{"status":"ok"}` returned 200 |
| Docker/compose/nginx | `docker compose up --build -d` | DEFERRED | Docker unavailable; `make verify` prints `DEFERRED: no Docker` |
| All migrations | `make verify` migration loop | PASS | migrations 001-004 and 005 applied; `\d` output showed saga/payment-era constraints |
| Allocator unit/property tests | `pytest tests/test_allocator.py tests/test_allocator_phase3.py` | PASS | exact DP, safety, split, >12-line budget, Hypothesis, and brute-force tests passed |
| Allocation benchmark | `python -m harness.alloc_bench --seed 7 --carts 2000 --output docs/alloc_report.md` | PASS | 1,673 solvable carts; DP beat greedy on shipments for 704 (42.08%) and distance for 605 (36.16%) |
| Payment determinism/witness | `pytest tests/test_payment_provider.py` | PASS | deterministic outcomes, proportions, and one witness row per ref passed |
| Happy checkout | `pytest tests/test_phase3_checkout.py::test_checkout_happy_path_timeline_and_explanation` | PASS | CONFIRMED order; ordered START/PAYMENT_PENDING/PAID/ALLOCATING/ALLOCATED/CONFIRMED timeline and explanation certificate |
| Decline compensation | `pytest tests/test_phase3_checkout.py::test_checkout_decline_compensates_stock` | PASS | stock returned to the pre-checkout level; second compensation attempt produced no second COMP_RELEASE |
| In-progress idempotent checkout | `pytest tests/test_phase3_checkout.py::test_checkout_replay_during_in_progress_returns_same_order_id` | PASS | cross-replica replay returned the same order UUID after a test-only delay |
| 500-request checkout replay | `pytest ...::test_checkout_same_key_500_replays_identical_response` | PASS | one order, one provider witness row, identical responses |
| Unknown payment | `pytest ...::test_unknown_keeps_confirming_past_original_ttl` | PASS | 202 PAYMENT_UNKNOWN, reservation stayed CONFIRMING, replay matched |
| Stock-sized load | `python -m harness.load --seed 73 --requests 1800 --concurrency 100 --mode stock-sized` | PASS | raw result: `{"demand_units":1800,"successful_units":829,"fill_rate":0.46055555555555555,"statuses":{"201":829,"409":971}}`; offline optimum 829, gap 0 |
| Stock-sized checker | `EVENT_LOG=logs/phase3-stock-sized.jsonl python -m harness.invariants` | PASS | I1-I7 and J1/J2 passed; J1 checked 971 rejections with zero unjustified decisions |
| 5,000 checkout load | `python -m harness.load --seed 73 --requests 5000 --concurrency 200 --mode checkout` | PASS | raw result: `{"checkout_statuses":{"200":1134,"202":86},"statuses":{"201":1220,"202":86,"409":3780}}` |
| 5,000 checkout checker | `EVENT_LOG=logs/phase3-checkout-5000.jsonl python -m harness.invariants` | PASS after I7 fix | I1-I7, J1, J2, M1-M3, O1-O2, and A1 all PASS; order counts were 944 CONFIRMED, 190 PAYMENT_DECLINED, 86 PAYMENT_UNKNOWN |
| Confirm/sweeper race | `pytest -s tests/test_phase3_races.py::test_confirm_vs_sweeper_fair_barrier_2000_rounds` | PASS | `CONFIRM_SWEEPER_FAIR_ROUNDS=2000`; `CONFIRM_WINS=1000 SWEEP_WINS=1000` |
| Release/sweeper race | `pytest -s tests/test_phase3_races.py::test_release_vs_sweeper_fair_barrier_2000_rounds` | PASS | 2,000 rounds, exactly one terminal ledger row each, both winners represented |
| Mutation matrix | `./scripts/verify_phase3_mutants.sh` | PASS | RANDOM_PAYMENT_REF→M3; DOUBLE_COMPENSATE→I3/I4/I7/O1; SKIP_COMMIT_LEDGER→I3/I7/O1; SWEEP_CONFIRMING→O1; healthy controls exited 0 |
| NO_EPOCH_CHECK | same mutation runner | EXPECTED SURVIVOR | no Phase 3 takeover actor exists; explicitly pending Phase 4 zombie test |
| Full zero-skip gate | `make verify` | PASS | `80 passed, 1 warning in 199.19s`; `verify_phase1: PASS (database-only mode)`; pytest reported zero skips |

## Raw final gate output

```text
== Step 8: zero-skip full test gate ==
.......... [ 90%]
........                                                                 [100%]
80 passed, 1 warning in 199.19s (0:03:19)
verify_phase1: PASS (database-only mode)
```

## Defects found and fixed

| defect | how found | fix |
|---|---|---|
| I7 treated confirmed COMMIT rows as zero available delta | 5,000-checkout checker initially reported 944 I7 failures while I1/I3 were otherwise consistent | I7 now replays confirmed `RESERVE + COMMIT` as `(-qty, 0, +qty)` per reservation |
| Confirm/sweeper test set expiry to `now()` and made checkout ineligible | first focused race run produced `CONFIRM_WINS=0 SWEEP_WINS=2000` | race uses a near-future expiry and opposing barriers; final run was 1000/1000 |
| Race test exhausted its ten-unit fixture stock | focused run returned an expected OUT_OF_STOCK at round 17 | race setup provisions isolated 2,500-unit capacity |
| In-progress replay exposed no business resource identity | direct replay returned a generic 202 or stale takeover could win | checkout records `idempotency.resource_id` after START and the test-only delay path verifies the same order UUID |
| Mutation harness used Phase 2 lowercase SKU and missed the target UNKNOWN state | first mutation harness run created no reservations and the sweep mutant survived | scenario uses seeded `SKU001` and targets `PAYMENT_UNKNOWN` explicitly |

## Known gaps

| severity | gap |
|---|---|
| blocker for container deployment acceptance | Docker, nginx, compose health, and container log checks were not executable |
| should-fix | `NO_EPOCH_CHECK` survives by design until Phase 4 introduces a real takeover/zombie actor |
| should-fix | Payment UNKNOWN is reported and retained; reconciliation is intentionally Phase 4 |
| acceptable | `SWEEPER_NO_CAS` is documented as equivalent to the healthy row-lock case; split-transaction stale selection is exercised separately |
| acceptable | The stock-sized harness reports a per-SKU offline capacity optimum; it does not model a future multi-line global optimizer beyond the pure allocator’s exact DP |

## Rubric self-score

| rubric line | score (0-4) | justification |
|---|---:|---|
| Names the hard core before coding starts | 4 | design commit `44687f5` precedes schema commit `1723ffc`; the design says the allocator is not the hard core |
| Consistency model chosen on purpose, failure modes stated | 4 | READ COMMITTED, CAS, failure table, actor-labelled state machines, and deterministic payment fencing are documented |
| Checker has teeth | 4 | 5,000-checkout run, I7 defect discovery, named mutation failures, J1 watermark replay, and checker-teeth tests all executed |
| Schema is a safety net | 4 | full gate applied all migrations and passed CHECK, trigger, uniqueness, state, legal-path, and concurrency tests |
| Diagram matches what is actually built | 4 | `docs/design.md` shows two native app replicas, Postgres inventory, and independent payment witness; Docker/nginx is explicitly marked deferred |

## Verdict

**READY FOR PHASE 4 in the native PostgreSQL scope.**

The remaining blockers are deployment-only Docker/nginx verification and the
intentional Phase 4 work for zombie takeover, saga recovery, and reconciliation.
No tested Phase 3 invariant or checker blocker remains.
