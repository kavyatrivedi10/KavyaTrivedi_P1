# Claims and evidence

| claim | command or artifact | status |
|---|---|---|
| Five warehouses, 200 stores, 50 SKUs | `make seed`; SQL distribution output | executed in native verification |
| Stock identity and ledger replay | `python -m harness.invariants`; `tests/test_checker_teeth.py` | executed |
| Payment amount is witnessed independently | `tests/test_checker_phase5.py`; `tests/test_witness_roles.py` | executed |
| Same-key replay is idempotent and hash mismatch is rejected | `tests/test_heldout_contracts.py` | executed with native replicas |
| Seeded scenarios are replayable | `harness/chaos_v2.py --seed N --replay chaos_runs/N.json` | harness available; each run is recorded separately |
| 20-mutant catalog is present | `harness/mutation_suite.py`; `docs/mutation_report.md` | catalog and fast gate executed; prior end-to-end rows are labeled |
| Docker/nginx deployment boots and serves both replicas | `docker compose up --build -d`; 20 healthz calls | local Docker boot PASS; post-kill fast-panel replay remains not fully PASS |
| Fill rate | `python -m harness.fill_rate` | quality metric, not an invariant |
| Latency | `python -m harness.perf` | environment-dependent; report records the run |

Quantitative claims in README or design documents must point to an artifact or
raw command output. A deferred deployment check is never counted as a pass.
