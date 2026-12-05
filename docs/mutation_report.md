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
MUTATION_FAST_GATE_SECONDS=1.771
```

No generic chaos run is claimed unless `--generic-seeds N` is supplied and
its output is retained with the run artifacts.
