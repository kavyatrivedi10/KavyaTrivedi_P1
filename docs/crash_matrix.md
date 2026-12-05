# Crash-point matrix

| crash point | recovery actor | observed evidence | status |
|---|---|---|---|
| before saga start | survivor/restarted replica | failpoint matrix and chaos runs | PASS in prior Phase 4 evidence |
| after payment | recovery resumes deterministic reference | H1/H4/H6 and zombie runs | PASS |
| before allocation | recovery allocates from persisted PAID state | failpoint matrix | PASS |
| after allocation | recovery confirms or compensates by epoch | failpoint matrix | PASS |
| before confirmation | recovery finalizes reservation/order | failpoint matrix | PASS |
| during compensation | compensation CAS and ledger replay | failpoint matrix | PASS |
| during recovery resume | another lease owner takes over | H1/H3 | PASS |
| during reconciler | persisted backoff and PAYMENT_UNKNOWN reconciliation | H6/H7 | PASS |
| DB partition | lease expiry and stale-owner fence | seed 9400 partition harness | PASS native |
| Docker/container kill | compose panel | Docker unavailable | NOT VERIFIED |

Raw counts and commands are retained in `docs/phase4_evaluation.md` and
`docs/phase5_evaluation.md`.
