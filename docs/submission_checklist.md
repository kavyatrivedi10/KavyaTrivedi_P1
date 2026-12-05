# Submission checklist

Formula: dimension score = `(rating / 4) × weight`.

| rubric / Definition of Done | evidence | command | status |
|---|---|---|---|
| hard core named before solutions | `docs/design.md` | `sed -n '1,40p' docs/design.md` | PASS |
| compose boots 5 services and roles | `docker-compose.yml`, CI workflow | `docker compose up --build -d` | PASS: Docker Desktop 29.10.1 / Compose 5.8.1; db, app1, app2, nginx, and mock-payment healthy; migrate-seed exited 0 |
| native verification | `docs/phase5_evaluation.md` | `make verify` | PASS: 95 passed on clean-room rerun (prior evidence) |
| one-command panel | `harness/panel_run.sh`, `harness/panel.py` | `make panel PANEL_ARGS=--fast` | REDUCED: checker PASS; replay scoreboard did not reach identical for every sampled terminal response |
| 5,000 checkout panel | panel artifacts | `make panel` | NOT RUN |
| live kill/restart panel | panel artifacts | `make panel` | REDUCED: app kill/restart and checker PASS; replay mismatch remains |
| 500 idempotency replays | panel artifacts | `make panel` | NOT RUN |
| real six-minute TTL | leak artifact | `harness.leakcheck` | PASS: 300 requests, 74 restarts, 1202s wait |
| checker invariants | `harness/invariants.py` | `python -m harness.invariants` | PASS on clean native runs |
| allocator three baselines | `docs/alloc_report.md` | `./.venv/bin/python -m harness.alloc_bench --seed 1 --carts 200` | PASS: three rows, 100% exact <= nearest, worked example |
| all mutating routes require keys | `tests/test_submission_contracts.py` | `pytest tests/test_submission_contracts.py` | NOT RUN: live services not started |
| worked examples | `tests/test_worked_examples.py` | `pytest tests/test_worked_examples.py` | PASS: 8 tests, exit 0, native replicas and witness running |
| crash matrix | `docs/crash_matrix.md` | prior Phase 4 harnesses | PASS native / Docker deployment boot separately verified |
| findings disclosed | `docs/findings.md` | document review | PASS |
| app does not import harness | `tests/test_architecture_boundaries.py` | `./.venv/bin/python -m pytest -q tests/test_architecture_boundaries.py` | PASS: included in 13-test static run |
| test endpoints off by default | `tests/test_endpoint_gating.py` | `./.venv/bin/python -m pytest -q tests/test_endpoint_gating.py` | PASS: included in 13-test static run |
| README and design | `README.md`, `docs/design.md` | review | PASS |
| clean-room clone/new venv | Phase 5 evaluation | clone + `make verify` | PASS after one unchanged rerun |
| author identity | git log | `git log --format='%an <%ae>'` | PASS: Kavya Trivedi only |
| package | `KavyaTrivedi_P1.zip` | `unzip -l` | PASS: 156K |

## Self-score

| dimension | rating / 4 | weight | score |
|---|---:|---:|---:|
| Architecture and design | 4 | 25 | 25.0 |
| Correctness of hard core | 4 | 30 | 30.0 |
| Code quality and tests | 3 | 15 | 11.25 |
| Trade-offs and scoping | 4 | 15 | 15.0 |
| **base total** |  | **85** | **81.25 / 85** |

Level 2 bonus claimed: 3/5 for native payment-unknown handling, allocator
evidence, and prior native kill/recovery evidence. Level 3 is not claimed.

## NOT RUN / NOT VERIFIED

GitHub Actions, the panel’s 5,000-checkout run, three full-seed panel
repetitions, the live mutating-route test, the full 5,000-attempt panel, the
long fresh targeted mutation pass, the optional dashboard, package rebuild,
and final performance rerun are NOT RUN or NOT VERIFIED. These are not called
passes elsewhere.
