# Phase 4 evaluation

This evaluation records only commands executed against the native PostgreSQL
16 instance and native supervisor. Docker was unavailable, so Docker-only
checks are deferred rather than reported as passed.

## 1. Check matrix

| check | command | result | evidence |
|---|---|---|---|
| Native environment | `pg_isready`; `psql "$DATABASE_URL" -c 'select version()'` | PASS | Native PostgreSQL accepted connections; the verification run began with `/tmp:5432 - accepting connections`. |
| Compose boot, nginx, health fan-out | `docker compose up --build -d` | DEFERRED: no Docker | Docker was not available; native supervisor was used instead. |
| Sorted migrations and schema | `make verify` with `VERIFY_DB_ONLY=1` | PASS | `\d` output showed stock checks, append-only ledger trigger, state checks, unique order/saga constraints, and Phase 4 due index. |
| Generator determinism | two same-seed generator runs plus `cmp`; different seed plus `cmp` | PASS | `same-seed SQL: identical`, `same-seed JSON: identical`, and both different-seed comparisons reported `differs`. |
| Clean seed counts | `make seed SEED=41` and SQL counts | PASS | `store 200`, `warehouse 5`, `skus 50`, `total_units 1200`, `stock_rows 10250`; warehouses 75%, stores 25%. |
| Clean invariants | `python -m harness.invariants` | PASS | I1-I8, M1-M3, O1-O3, and A1 printed PASS; J1/J2 explicitly printed `SKIPPED_NOT_QUIESCENT` because no load event log was supplied. |
| Targeted Phase 1 tests | `pytest --strict-markers -rs tests/test_checker_teeth.py tests/test_schema_safety.py tests/test_row_cas_smoke.py` | PASS | `15 passed in 1.25s`. |
| Full native test suite | `pytest -rs` under `make verify` | PASS | `85 passed, 1 warning in 218.96s (0:03:38)`; zero skipped tests. |
| Failpoint crash matrix | `python -m harness.chaos --matrix` | PASS | All nine rows had `hit: true`, `checker_exit: 0`; seeds 5000-5008; recovery row took 8.58s. |
| Healthy zombie, after payment | `python -m harness.zombie --point after_payment --seed 7451` | PASS | `response:409:{"detail":"SAGA_LOST_OWNERSHIP"}`, one provider row, `takeover_converged: true`, `checker_exit: 0`. |
| Healthy zombie variants | `harness.zombie` at before_allocate and before_confirm | PASS | Seeds 7441 and 7442 returned stale-owner 409, converged CONFIRMED, provider rows `(1, 1)`, checker exit 0. |
| `NO_EPOCH_CHECK` zombie | `harness.zombie --point before_allocate --mutation NO_EPOCH_CHECK --seed 7452` | PASS: mutant killed | Checker exit 1 with named `FAIL I3`, `FAIL I7`, and `FAIL O2`; replay showed `replay_res=-2`, `replay_sold=3`. |
| `SKIP_FENCE_ON_STOCK_WRITE` | zombie before_allocate, seed 7444 | PASS: mutant killed | Checker exit 1 with `FAIL I3`, `FAIL I7`, and `FAIL O2`. |
| `CANCEL_SKIPPED` | 1,000 always-unknown checkout attempts, seed 7446 | PASS: mutant killed | Checker exit 1 with `FAIL M1 payment witness: 711 offending rows`. |
| `RESUME_RECALLS_NEW_REF` | recovery failpoint, seed 7445 | PASS: mutant killed | Checker exit 1 with `FAIL M1 payment witness` and an orphan fresh payment ref. |
| `RECOVERY_NO_SKIP_LOCKED` | two replicas, expired saga seed 7447 | PASS: mutant killed | Checker exit 1 with `FAIL O3 recovery takeover uniqueness`, sample count 2 for old epoch 1. |
| Scaled leak test | `python -m harness.leakcheck --duration 10 --seed 7450` | PASS | `LEAKCHECK_REQUESTS=60 RESTARTS=15 WAIT_SECONDS=6`; all safety, ledger, order, saga, and payment checks PASS. |
| Payment normal, 1,000 checkouts | `harness.payment_adversarial`, seed 7600 | PASS | `checkout_statuses {"200":736,"202":37}`, checker exit 0. |
| Payment charge-then-timeout, 1,000 checkouts | adversarial seed 7610, settle 15s | PASS | `checkout_statuses {"202":695}`, checker exit 0. The earlier 4s settle attempt failed M1; the code was not changed, the test settle window was corrected. |
| Payment late-answer, 1,000 checkouts | adversarial seed 7602 | PASS | `checkout_statuses {"200":746,"202":50}`, checker exit 0. |
| Payment flapping, 1,000 checkouts | adversarial seed 7603 | PASS | `checkout_statuses {"202":723}`, checker exit 0. |
| Payment lost-reply, 1,000 checkouts | adversarial seed 7611, settle 15s | PASS | `checkout_statuses {"202":681}`, checker exit 0. |
| 2,000-round confirm/sweeper natural barrier | Phase 4 rerun | NOT RUN: not executed in this continuation | Existing Phase 3 evidence was a balanced 1,000/1,000 schedule; the required same-instant barrier rerun is still outstanding. |
| Release/sweeper natural barrier counts | Phase 4 rerun | NOT RUN: not executed in this continuation | No new honest barrier output was captured. |
| 200 recovery-crash iterations | Phase 4 test | NOT RUN: not executed | A single recovery failpoint matrix row was run; the 200-iteration acceptance run remains. |
| 500 recovery-race rounds | Phase 4 test | NOT RUN: not executed | The two-recoverer unit test passed, but not the requested 500-round run. |
| DB partition / TCP blackhole | Phase 4 chaos | NOT RUN: no TCP proxy implemented | Native Postgres was available, but the requested partition proxy was not built or run. |
| Full-scale five-minute TTL leak run | `make leakcheck` with production TTL | NOT RUN: not executed | Only the scaled 10-second/6-second wait run was executed. |

## 2. Defects found and fixed

| defect | how found | fix commit |
|---|---|---|
| Recovery retried `ALLOCATED` as allocation and left sagas nonterminal | failpoint matrix checker reported O2 | `cb4c5fa` |
| Chaos runner reused stale processes and checked a deliberately crashed port | matrix health failure and stale port state | `9b9ee52` |
| Zombie failpoint fired again after SIGCONT | zombie request did not reach its stale-owner branch | `cb4c5fa` |
| Stale checkout terminal response could be written by recovery after takeover | recovery/idempotency review | `cb4c5fa` |
| Leak harness stopped workers before its final expiry pass | scaled leak run retained expired holds | `9b9ee52` |
| Python application clock appeared in the expiry mutant | static grep against AGENTS.md rule | `cb4c5fa` |
| Clean Phase 3 unknown test depended on a probabilistic provider sample | full pytest failed to observe UNKNOWN | `9b9ee52`; test-only provider mode makes the sample deterministic |

## 3. Known gaps

| severity | gap |
|---|---|
| blocker | Docker Compose/nginx boot and two-replica LB fan-out were not executable on this machine. |
| blocker | The required 2,000-round natural confirm/release-vs-sweeper barrier evidence was not rerun. |
| should-fix | The requested 200 recovery-crash and 500 recovery-race scale runs were not executed. |
| should-fix | DB partition/TCP blackhole chaos was not implemented or run. |
| should-fix | The unscaled five-minute TTL leak run was not executed. |
| acceptable | The provider is still a deterministic mock, not a real gateway; this is explicitly cut from Phase 4. |
| acceptable | J1/J2 are correctly marked `SKIPPED_NOT_QUIESCENT` when no event/log inputs are supplied; the zero-skip pytest gate still passed. |

## 4. Rubric self-score

| rubric | score | justification |
|---|---:|---|
| Crash recovery | 3/4 | All nine failpoints were hit and recovered with checker exit 0; the 200-iteration recovery-crash requirement remains. |
| Fencing / zombie test | 4/4 | Healthy SIGSTOP/SIGCONT returned `SAGA_LOST_OWNERSHIP`; NO_EPOCH_CHECK was killed by I3/I7/O2. |
| PAYMENT_UNKNOWN and late-charge safety | 3/4 | Reconciler, cancellation witness, provider fence, and 1,000-request timeout/late-answer modes passed; DB-partition and broader race scale remain. |
| Chaos matrix | 3/4 | Native nine-failpoint matrix passed with every failpoint hit; Docker and TCP partition scenarios were not run. |
| Checker teeth / mutations | 4/4 | Phase 1 targeted tests passed; Phase 4 NO_EPOCH_CHECK, stock-fence, cancel, new-ref, and no-SKIP-LOCKED mutants were caught by named invariants. |
| Diagram matches build | 4/4 | `docs/design.md` now describes the native supervisor, both workers on both replicas, and the separate payment witness database. |

## 5. Verdict

NOT READY FOR PHASE 5.

The implemented native Phase 4 paths are coherent and the executed checker,
crash, zombie, mutation, payment, leak, and zero-skip test evidence is strong.
The blockers are the unavailable Docker/Compose/nginx environment, the missing
2,000-round natural race evidence, and the unexecuted 200/500 crash/recovery
scale runs, DB partition scenario, and full five-minute leak run. Phase 5
should wait until those acceptance rows are executed and recorded.
