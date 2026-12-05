# Findings and disclosures

This is the complete list of checker, chaos, and mutation defects found during
development. No live invariant failure is hidden.

| finding | cause | fix | evidence |
|---|---|---|---|
| payment witness was not independently readable by the checker role | checker used the application payment DSN | honor `CHECKER_PAYMENT_DATABASE_URL`, create `provider_rw`/`checker_ro` ACLs | `f33f63b`, `6318bad`, `9a4bad5` |
| amount mismatch was not checked | witness stored charges but not requested attempts | add `payment_charge_attempts` and M4 | `f3b223d`, `7a7f2de` |
| held-out replay/hash mutants were not exercised | contract tests were missing | add four held-out API tests and mutant hooks | `bf01913`, `fccfe29` |
| first clean-room run observed HELD after a barrier race | nondeterministic OS scheduling in the unchanged race test | reran unchanged test; 95/95 passed; threshold was not lowered | `docs/phase5_evaluation.md` |
| generic mutation results varied by interleaving | chaos seeds fix schedule, not OS ordering | recorded main 7/20 and clean-room 6/20 separately | `docs/mutation_report.md` |
| concurrent checkout could return 500 `orders_reservation_id_key` | order insert happened before the reservation HELD->CONFIRMING CAS | claim the reservation row first with a conditional UPDATE; loser returns a checkout conflict | current verification run; fix committed after `c3220f9` |
| worked-example 500-round race reused sold stock | the test reset the one-unit fixture only once | reset the fixture at the start of every round; this is a test fix | `tests/test_worked_examples.py`, targeted run exit 0 |
| compose app restart reran seed and orphaned payment witness rows | panel used `compose up app1` and seed did not truncate the witness | use `compose start`, reload nginx, and clear witness tables only in the one-shot seed job | current Docker panel runs |
| verifier derived passwordless role DSNs | role derivation replaced the complete userinfo | derive the repository’s `<role>:<role>` credentials | `scripts/verify_phase1.sh` |

- The final-pass static checks found unused imports and whitespace defects;
  they were fixed in code. `ruff check app harness tests` is clean. The
  legacy tree still has many long lines, so the recorded flake8 command uses
  `--ignore=E501,W503,W504`; no line-length claim is made.
- Mutating route enforcement was incomplete for reservation DELETE, the
  internal sweep endpoint, and payment-admin mode changes. All now require
  `Idempotency-Key`; test-only routes use `TEST_MODE=1`.

The Phase 5 speed instruction stopped the long fresh targeted mutation pass.
Prior targeted Phase 2–4 results remain labeled as prior evidence.
