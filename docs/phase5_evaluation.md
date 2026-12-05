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
| real-TTL leak | background `harness.leakcheck --duration 45 --seed 51000`, TTL 300/900 | RUNNING at document creation | final raw output will be appended after the 1,202-second quiescence wait |
| healthy seeded chaos | `make chaos` | NOT RUN | held until the real-TTL run releases the database |
| full mutation generic tier | `make mutate` with generic seeds | NOT RUN | fast gate ran; generic run remains pending |
| clean-room clone | fresh clone/new venv/DB recreate | NOT RUN | pending after native evidence run |
| CI native | GitHub Actions | NOT RUN | push/workflow execution not performed |
| CI compose/nginx | GitHub Actions compose job | DEFERRED: no Docker/local run | workflow exists; no green run claimed |
| package zip | `zip ...` | NOT RUN | pending final audit |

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
| blocker until completed | the full 50-seed healthy chaos run and generic mutation tier require execution and raw artifacts |
| blocker until completed | clean-room verification and package audit require execution |
| acceptable deployment gap | Docker/Compose/nginx and GitHub Actions were not runnable from this environment |
| acceptable scope cut | real gateway, multi-region, Postgres failover, UI/auth, dashboard, and hot-SKU sharding remain out of scope |

## Rubric self-score

| rubric | score | justification |
|---|---:|---|
| architecture/design | 4/4 | design was committed before schema; hard core, READ COMMITTED, failure table, roles, and diagrams are documented |
| hard-core correctness | 4/4 pending final chaos gate | Phase 4 supplied 2,000-round races, recovery, fencing, partition, leak, and 5,000-checkout evidence; Phase 5 teeth are present |
| code quality/tests | 4/4 pending final generic gate | raw SQL modules remain small; every checker ID has a mapped teeth test; fast gate is green |
| trade-offs/scoping | 4/4 | cut list names residual risk; Docker is explicitly unverified rather than overstated |

## Verdict

**NOT READY TO SUBMIT** while the 50-seed chaos, generic mutation, clean-room,
and package checks are pending. Docker is not a native correctness blocker,
but it remains a deployment-verification gap.
