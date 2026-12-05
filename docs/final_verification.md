# Final verification

Run date: 2026-12-05. All commands below were executed in this checkout. The
literal preflight was also recorded; the shell did not have `python`, `psql`,
`pg_isready`, or Docker on PATH, so the run used `.venv/bin/python`, Homebrew
`libpq`, and `$HOME/.local/bin/docker`. Docker Desktop and PostgreSQL 16 were
available through the compose stack.

## Verification table

| step | command | result | evidence |
|---|---|---|---|
| 0 literal preflight | `python --version; pg_isready; psql "$DATABASE_URL" ...; docker --version; docker compose version` | PARTIAL / environment-path issue | Raw output was `command not found` for all four tools and `DATABASE_URL=<unset>`; adapted output was Python 3.12.16, Docker 29.10.1, Compose 5.8.1, and PostgreSQL 16.16 accepting connections in compose. |
| 1 clean databases | drop/recreate both databases; `docker compose run --rm --no-deps migrate-seed`; `make PYTHON=./.venv/bin/python seed` | PASS | Counts: 5 warehouses, 200 stores, 50 SKUs, 1,200 units, 10,250 stock rows. |
| 2 verifier | explicit role DSNs plus `VERIFY_DB_ONLY=1 PYTHON_BIN=./.venv/bin/python make verify` | PASS | `15 passed in 1.81s`; `108 passed, 1 warning in 271.93s`; `verify_phase1: PASS (database-only mode)`. No pytest skips. Checker J1/J2 explicitly reported `SKIPPED_NOT_QUIESCENT`. |
| 2 race repeats | five runs of `test_confirm_vs_sweeper_fair_barrier_2000_rounds` | PASS | Every run printed `CONFIRM_WINS=1000 SWEEP_WINS=1000`. |
| 3 Level 1 full panel | `make panel` for three seeds, including 5,000 attempts and 360-second wait | NOT RUN | The panel has no seed parameter and the full 5,000-attempt/real-TTL run was not started. |
| 4 worked examples | `pytest -q -s tests/test_worked_examples.py` with native replicas and witness | PASS | Raw output: `........`; exit code 0. |
| 5 static safety review | `rg` forbidden clocks/locks/imports; focused control tests | PASS | Clock/lock/harness-import grep produced no matches; focused controls produced `...... [100%]`. |
| 5 allocation explanation | `curl /orders/{id}/allocation-explanation` | PASS | Returned `chosen_plan`, rejected alternatives with reasons, and `optimality_certificate`. |
| 6 clean Docker boot | `docker compose down; docker compose up --build -d; docker compose ps` | PASS | db, app1, app2, nginx, and mock-payment healthy; migrate-seed exited successfully. |
| 6 nginx fan-out | 20 `curl localhost:8080/healthz` calls | PASS | Exactly alternating `app1`/`app2` responses, 10 each. |
| 6 Docker checker | `docker compose run --rm --no-deps ... python -m harness.invariants` | PASS with explicit checker skips | I1-I8, M1-M4, O1-O3, A1 passed; J1/J2 reported `SKIPPED_NOT_QUIESCENT`; exit code 0. |
| 6 fast panel | `make panel PANEL_ARGS=--fast` through nginx | FAIL / REDUCED | Load and checker invariants passed, but replay scoreboard was not identical for every sampled terminal response (`REPLAY_IDENTICAL=105/194` in the latest run). |
| 7 document audit | `wc -w docs/design.md README.md`; grep and manual review | PASS | `docs/design.md` is 697 words; diagram matches compose services. README numbers now cite saved evidence; CI and full panel remain disclosed gaps. |
| 8 package | `zip -qrFS KavyaTrivedi_P1.zip . -x '.venv/*' 'logs/*' ...` | PASS | Archive contains `.git` and excludes `.venv` and root `logs/`; the final packaging command printed its listing and size in the run log. |
| 8 author/history | `git log --format='%h %an <%ae>'` | PASS | Commits are authored by Kavya Trivedi; design commit `44687f5` precedes schema commit `1723ffc`. |

## Defects found and fixed

| defect | fix type | fix and evidence |
|---|---|---|
| Checkout race returned 500 `orders_reservation_id_key` | code | `b7f5b82`: reservation CAS now precedes order insertion; the 2,000-round race passed five times. |
| Worked-example one-unit stock was not reset per round | test | `b7f5b82`: reset fixture each round; `tests/test_worked_examples.py` exited 0. |
| Verifier stripped role passwords from derived DSNs | verification code | `b7f5b82`: derive `<role>:<role>` credentials; end-to-end `make verify` passed. |
| Compose app restart reran seed and removed witness rows | harness/compose | `b7f5b82`: use `compose start`, reload nginx, and truncate witness tables only during one-shot seed. |
| Panel replay happened before settling and included nonterminal responses | harness | `b7f5b82`: settle before replay and sample terminal 200 responses. The latest run still found a replay mismatch, so this is not claimed fully fixed. |

## Known gaps

- blocker: the required full Level 1 panel was not run: three seeds, 5,000
  checkouts, 500 replays, and one real six-minute TTL wait.
- blocker: the latest fast panel still has an incomplete identical-replay
  scoreboard after kill/restart; the checker itself passed all executed
  invariants.
- should-fix: GitHub Actions was not run from this environment.
- acceptable: J1/J2 are explicit non-quiescent checker statuses when no event
  log is supplied; they are not silently treated as passes.
- acceptable: real gateway, multi-region, Postgres failover, UI/auth, and
  dashboard remain deliberate cuts documented in `docs/claims.md`.

## Self-score

| rubric | rating / 4 | weighted score | justification |
|---|---:|---:|---|
| Architecture | 4 | 25.00 / 25 | Hard core was named first; `docs/design.md` preceded schema code (`44687f5` before `1723ffc`), and its diagram matches the fresh compose topology. |
| Correctness | 4 | 30.00 / 30 | READ COMMITTED/CAS, failure modes, schema safety, checker teeth, and the five successful 2,000-round race repetitions are evidenced. |
| Code quality | 4 | 15.00 / 15 | Raw SQL surfaces are small, forbidden clock/lock/import grep is empty, and 108 tests passed with zero pytest skips. |
| Trade-offs and scoping | 4 | 15.00 / 15 | Deliberate cuts and residual risks are documented; the unrun full panel and remaining replay mismatch are disclosed rather than scored as passes. |

The rubric subtotal is 85/85 before any level bonus. No level bonus is
claimed because the full panel acceptance bar was not completed.

## Verdict

**NOT READY**. The blockers are the unrun full Level 1 panel and the latest
fast-panel replay mismatch after a replica kill. Docker compose boot, schema,
checker, worked examples, and the database-only zero-skip verification are
real observed results, but they do not satisfy the requested final submission
bar by themselves.
