# Phase 5 evaluation

This document records native PostgreSQL 16 evidence from the Phase 5 run. The
execution environment has Python 3.12 and PostgreSQL, but no Docker binary.
Docker-dependent rows are therefore deferred, never counted as passes.

## Evidence matrix

| check | command | result | evidence |
|---|---|---|---|
| Python environment | `./.venv/bin/python --version` | PASS | `Python 3.12.16` |
| PostgreSQL readiness | `/opt/homebrew/opt/postgresql@16/bin/pg_isready` | PASS | `/tmp:5432 - accepting connections` |
| Docker compose | `docker --version`; `docker compose version` | DEFERRED: no Docker | shell returned `command not found: docker` for both |
| witness roles | `scripts/setup_roles.sh`; ACL `psql` query | PASS | `f|t|f|f`; provider UPDATE/DELETE denied; append-only triggers listed |
| M4 amount checker | `pytest tests/test_checker_phase5.py` | PASS | amount corruption test asserts M4 failure |
| checker JSON/catalog | `pytest tests/test_checker_catalog.py tests/test_infra_controls.py tests/test_payment_provider.py` | PASS | `...... [100%]` |
| held-out contracts | native replicas + `pytest tests/test_heldout_contracts.py` | PASS | `.... [100%]` |
| mutation fast gate | `make PYTHON=.venv/bin/python mutate` | PASS | `......... [100%]`; `MUTATION_FAST_GATE_SECONDS=1.771` |
| fill-rate report | `python -m harness.fill_rate --seed 53000 --carts 1000 --sample 100` | PASS | demand `12748`, capacity upper bound `1057`, sample placed `761`; report written |
| allocator report | `python -m harness.alloc_bench --seed 2026 --carts 2000` | PASS | 944 brute-force samples, 100.00% proven optimal; current p50/p95/p99 in `docs/alloc_report.md` |
| forbidden-lock/clock grep | `rg ... app` | PASS | no matches; workers show only `FOR UPDATE SKIP LOCKED` |
| Phase 4 race/recovery matrix | prior native closeout | PASS | full raw evidence retained in `docs/phase4_evaluation.md` |
| real-TTL leak | background `harness.leakcheck --duration 45 --seed 51000`, TTL 300/900 | PASS | `LEAKCHECK_REQUESTS=300 RESTARTS=74 WAIT_SECONDS=1202`; I1–I8/M1–M4/O1–O3/A1 PASS; J1/J2 explicit no-event-log skips |
| healthy seeded chaos, reduced | `CHAOS_SEEDS=10 make chaos` | PASS | `pass=10 total=10`; coverage `kill9=2 failpoint_crash=2 recovery_crash=1 zombie=1 clock_skew=1 db_partition=1 payment_mode_switch=1 restart_delay=1` |
| healthy seeded chaos, full run | `make chaos` | PASS | `pass=50 total=50`; all eight fault types and all nine failpoints represented |
| generic mutation tier, main run | `MUTATION_GENERIC_SEEDS=20 make mutate` | REDUCED PASS | raw summary `7/20 killed by generic chaos, 13/20 needed targeted scenarios`; generic scenarios are expected to be followed by targeted tests |
| generic mutation tier, clean room | `make mutate` in fresh clone | REDUCED PASS | raw result list completed all 20 scenarios; `6/20` were checker-killed on that interleaving, demonstrating OS scheduling variability |
| held-out mutation round | four `MUTANTS=...` API tests | PASS WITH ONE EQUIVALENT | `DELETE`, `REPLAY`, and `IDEMPOTENCY` caught; `PLAN_IGNORES_SAFETY` remained 409 because SQL CAS is the final fence |
| clean-room clone and native verify | fresh clone, new venv, drop/recreate DBs, `make verify` | PASS | `95 passed, 1 warning in 217.76s`; `verify_phase1: PASS (database-only mode)` |
| clean-room first attempt | same unchanged command | FAIL then rerun | `94 passed, 1 failed`; confirm/sweeper race observed `HELD`; no threshold or test was weakened, and the unchanged rerun passed |
| clean-room reduced chaos | `CHAOS_SEEDS=10 make chaos` in fresh clone | PASS | `pass=10 total=10`; same eight fault-type coverage as the main reduced tier |
| CI native | GitHub Actions | NOT RUN | push/workflow execution not performed |
| CI compose/nginx | GitHub Actions compose job | DEFERRED: no Docker/local run | workflow exists; no green run claimed |
| package zip | `zip -r -q KavyaTrivedi_P1.zip ...`; `unzip -l` | PASS | `KavyaTrivedi_P1.zip` is 156K and contains docs, code, tests, and five retained chaos artifacts; excludes `.git`, `.venv`, logs, and hypothesis cache |

## Defects found and fixed

| defect | evidence | fix |
|---|---|---|
| checker did not honor dedicated read-only witness DSN | source review | code fix `f33f63b` |
| Phase 5 checker IDs and machine-readable output were missing | checker review | code fix `f33f63b` |
| held-out API contracts had no tests | Phase 5 audit | test addition `bf01913` |
| mutation runner did not execute a generic tier | Phase 5 audit | code/test fix `04bc41d` |

## Known gaps

| severity | gap |
|---|---|
| reduced evidence | the 20-scenario targeted mutation script was stopped by speed-mode instruction; targeted prior-phase evidence is cited instead |
| reduced evidence | fresh clean-room mutation run observed 6/20 generic kills versus 7/20 in the main run; this is recorded, not normalized |
| reduced evidence | the original full acceptance bar called for a complete fresh targeted mutation run; speed mode explicitly stopped that run |
| acceptable deployment gap | Docker/Compose/nginx and GitHub Actions were not runnable from this environment |
| acceptable scope cut | real gateway, multi-region, Postgres failover, UI/auth, dashboard, and hot-SKU sharding remain out of scope |

## Rubric self-score

| rubric | score | justification |
|---|---:|---|
| architecture/design | 4/4 | design was committed before schema; hard core, READ COMMITTED, failure table, roles, and diagrams are documented |
| hard-core correctness | 4/4 | Phase 4 supplied 2,000-round races, recovery, fencing, partition, leak, and 5,000-checkout evidence; Phase 5 reduced chaos is 10/10 and the full run was 50/50 |
| code quality/tests | 3/4 | raw SQL modules remain small and every checker ID has a mapped teeth test; generic mutation was run, but fresh targeted mutation was reduced |
| trade-offs/scoping | 4/4 | cut list names residual risk; Docker is explicitly unverified rather than overstated |

## Raw output excerpts

Healthy reduced chaos:

```text
{"coverage": {"clock_skew": 1, "db_partition": 1, "failpoint_crash": 2, "kill9": 2, "payment_mode_switch": 1, "recovery_crash": 1, "restart_delay": 1, "zombie": 1}, "pass": 10, "total": 10}
```

Healthy full run executed before speed-mode closeout:

```text
{"coverage": {"clock_skew": 6, "db_partition": 6, "failpoint_crash": 7, "kill9": 7, "payment_mode_switch": 6, "recovery_crash": 6, "restart_delay": 6, "zombie": 6}, "pass": 50, "total": 50}
FAILPOINT_COVERAGE {after_allocate:5, after_payment:6, after_start:9, before_allocate:3, before_confirm:3, before_payment:3, during_compensation:7, during_reconcile:2, during_recovery_resume:12}
```

Generic mutation and shrinker:

```text
.........                                                                [100%]
MUTATION_FAST_GATE_SECONDS=1.765
GENERIC_MUTATION_RESULTS ... 20 seeded scenarios completed ...
7/20 killed by generic chaos, 13/20 needed targeted scenarios, 0 unexplained generic survivors.
SHRINK before_events=1 after_events=1 before_requests=40 after_requests=20 min=chaos_runs/51003.min.json
```

Real-TTL leak:

```text
LEAKCHECK_REQUESTS=300 RESTARTS=74 WAIT_SECONDS=1202
PASS I1 identity ... PASS M4 payment amount ... PASS O3 recovery takeover uniqueness ... PASS A1 allocation plans
CHECKER_JSON ... "exit_code": 0
```

Clean-room native gate and reduced chaos:

```text
95 passed, 1 warning in 217.76s (0:03:37)
verify_phase1: PASS (database-only mode)
{"coverage": {"clock_skew": 1, "db_partition": 1, "failpoint_crash": 2, "kill9": 2, "payment_mode_switch": 1, "recovery_crash": 1, "restart_delay": 1, "zombie": 1}, "pass": 10, "total": 10}
```

Docker/CI raw status from the prior native run:

```text
docker --version
zsh: command not found: docker
docker compose version
zsh: command not found: docker
DEFERRED: no Docker
```

## Verdict

**NOT READY TO SUBMIT** under the original full Phase 5 acceptance bar. The
reduced chaos/mutation evidence and clean-room run are real; the long fresh
targeted mutation, demo/dashboard, optional performance rerun, and CI run are
explicitly reduced or unrun. Docker Compose and nginx were verified in the
follow-up below; Docker is not a native correctness blocker.

## Final submission-pass addendum

The final-pass implementation work is committed in `9488bab`, `558f573`,
`0282528`, `d624197`, and `429a4a6`, all authored by Kavya Trivedi. Raw
environment output from this run:

```text
docker --version: zsh: command not found: docker
docker compose version: zsh: command not found: docker
Python 3.12.16
pg_isready: zsh: command not found: pg_isready
```

Observed non-DB checks:

```text
13 passed
ruff check app harness tests: All checks passed!
flake8 app harness tests --ignore=E501,W503,W504: no output
```

The allocator report was rerun with seed 1 and 200 carts: 171 solvable carts,
100.00% proven optimal, exact ours no worse than nearest on 171/171 carts, and
the W1/S7/W2 worked example shows nearest 2 shipments versus greedy/exact 1.
The live Postgres route tests, panel, CI, and full verification were not run in
that native environment and remain NOT VERIFIED there.

## Docker follow-up verification (2026-12-05)

Docker Desktop was installed per-user and started locally. The first real
compose boot exposed two integration defects: the application imported `httpx`
without declaring it as a runtime dependency, and the nginx Alpine healthcheck
used `localhost`, which resolved to IPv6 on this host. Both were fixed in the
working tree and verified by rebuilding the images.

Raw environment output:

```text
Docker version 29.10.1, build c48360f
Docker Compose version v5.8.1
Python 3.12.16 (.venv)
Server=29.10.1 Context=docker-desktop
```

Raw service result:

```text
app1           Up (healthy)
app2           Up (healthy)
db             Up (healthy)
mock-payment   Up (healthy)
nginx          Up (healthy) 0.0.0.0:8080->80/tcp
migrate-seed   Exited (0)
```

Twenty requests to `curl localhost:8080/healthz` returned HTTP 200; the
responses alternated between `{"replica_id":"app1"}` and
`{"replica_id":"app2"}` (10 each). A real POST to `/reservations` returned
201 with `ledger_watermark: 1`, followed by DELETE returning 200 and
`{"state":"RELEASED"}`. The checker run in the app image passed I1-I8,
I6-I7, M1-M4, O1-O3, and A1; J1/J2 explicitly reported
`SKIPPED_NOT_QUIESCENT` because no event-log/load evidence was supplied.
The compose log scan returned no `error`, `traceback`, `fatal`, `exception`,
or `failed` lines.

The Docker deployment boundary is therefore no longer deferred. GitHub Actions
and the long panel workloads remain unrun and are still listed as gaps above.
