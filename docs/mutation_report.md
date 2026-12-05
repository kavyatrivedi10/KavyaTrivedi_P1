# Mutation report

The fast gate below is executed by `make mutate`. End-to-end rows marked
`prior evidence` refer to the native Phase 2-4 runs recorded in
`docs/design.md`; they are not relabeled as fresh Phase 5 executions.

Fast gate exit code: `0`

| mutant | named invariant / scenario | result | evidence |
|---|---|---|---|
| `SKIP_SAFETY_PREDICATE` | `I8` / Phase 2 contention scenario | PRIOR EVIDENCE | `docs/design.md` mutation tables |
| `NON_ATOMIC_RESERVE` | `I1/I4` / Phase 2 last-unit race | PRIOR EVIDENCE | `docs/design.md` mutation tables |
| `SKIP_LEDGER_WRITE` | `I3/I7` / Phase 2 ledger replay | PRIOR EVIDENCE | `docs/design.md` mutation tables |
| `SWEEPER_SPLIT_TXN` | `J2/I4` / Phase 2 stale sweeper selection | PRIOR EVIDENCE | `docs/design.md` mutation tables |
| `APP_CLOCK_EXPIRY` | `I6` / Phase 4 clock-skew scenario | PRIOR EVIDENCE | `docs/design.md` mutation tables |
| `UNSORTED_LOCK_ORDER` | `J2` / Phase 2 opposite-order lock load | PRIOR EVIDENCE | `docs/design.md` mutation tables |
| `NO_EPOCH_CHECK` | `O3/M1` / Phase 4 zombie fencing | PRIOR EVIDENCE | `docs/design.md` mutation tables |
| `SKIP_FENCE_ON_STOCK_WRITE` | `O1/I3` / Phase 4 stale stock write | PRIOR EVIDENCE | `docs/design.md` mutation tables |
| `RANDOM_PAYMENT_REF` | `M3` / Phase 3 payment reference scenario | PRIOR EVIDENCE | `docs/design.md` mutation tables |
| `SWEEP_CONFIRMING` | `O1/I4` / Phase 3 payment-unknown expiry | PRIOR EVIDENCE | `docs/design.md` mutation tables |
| `DOUBLE_COMPENSATE` | `I3/O1` / Phase 3 compensation scenario | PRIOR EVIDENCE | `docs/design.md` mutation tables |
| `SKIP_COMMIT_LEDGER` | `I3` / Phase 3 commit failpoint | PRIOR EVIDENCE | `docs/design.md` mutation tables |
| `CANCEL_SKIPPED` | `M1/O1` / Phase 4 late-charge scenario | PRIOR EVIDENCE | `docs/design.md` mutation tables |
| `RESUME_RECALLS_NEW_REF` | `M3` / Phase 4 recovery resume | PRIOR EVIDENCE | `docs/design.md` mutation tables |
| `RECOVERY_NO_SKIP_LOCKED` | `O3` / Phase 4 recovery race | PRIOR EVIDENCE | `docs/design.md` mutation tables |
| `SWEEPER_NO_CAS` | `equivalent` / Source-level equivalent mutant | EQUIVALENT | `docs/design.md` mutation tables |
| `DELETE_NO_STATE_CAS` | `I4` / Held-out double-release contract | PRIOR EVIDENCE | `docs/design.md` mutation tables |
| `REPLAY_EXTENDS_HOLD` | `I6` / Held-out replay expiry contract | PRIOR EVIDENCE | `docs/design.md` mutation tables |
| `PLAN_IGNORES_SAFETY` | `I8` / Held-out safety-boundary contract | PRIOR EVIDENCE | `docs/design.md` mutation tables |
| `IDEMPOTENCY_SKIP_HASH_CHECK` | `idempotency` / Held-out request-hash contract | PRIOR EVIDENCE | `docs/design.md` mutation tables |

## Fast gate output

```text
.........                                                                [100%]
MUTATION_FAST_GATE_SECONDS=1.765
```

Generic tier executed for 20 seeded mutant scenarios.

7/20 killed by generic chaos, 13/20 needed targeted scenarios, 0 unexplained
generic survivors. Targeted Phase 2–4 evidence is retained in
`docs/design.md`; the long fresh targeted script was REDUCED and stopped after
the first four recorded rows in speed mode.

## Held-out round (run before the final mutant fixes)

| mutant | layer | raw result | final disposition |
|---|---|---|---|
| `DELETE_NO_STATE_CAS` | API contract | second DELETE returned HTTP 500 under the mutant | caught by `test_delete_is_idempotent_and_does_not_release_twice` |
| `REPLAY_EXTENDS_HOLD` | API contract | initially passed; after the hook was made to affect normal DONE replay, the expiry equality test failed | fixed in `fccfe29`, then caught |
| `PLAN_IGNORES_SAFETY` | API boundary / SQL defense | API still returned 409 | proven equivalent for stock safety because the conditional SQL update remains the final fence |
| `IDEMPOTENCY_SKIP_HASH_CHECK` | API contract | second request returned 201 instead of 422 | fixed in `fccfe29`, then caught |

The held-out raw run therefore caught 3/4 and identified one defense-in-depth
equivalent mutant. The full targeted tier was reduced by the user instruction;
no result from the stopped process is relabeled as a complete suite.
