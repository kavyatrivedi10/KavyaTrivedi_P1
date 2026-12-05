# Test map

| file | risk attacked |
|---|---|
| `test_schema.py`, `test_schema_safety.py` | schema checks, uniqueness, append-only ledger |
| `test_checker_teeth.py` | I1–I5 corruption detection |
| `test_checker_phase2.py`, `test_checker_phase3.py`, `test_checker_phase5.py` | I6–I8, J1/J2, M1–M4, O1/O2, A1 |
| `test_row_cas_smoke.py` | last-unit conditional-update race |
| `test_api_reservations.py`, `test_idempotency_recovery.py` | holds, expiry, retries, takeover |
| `test_phase3_checkout.py`, `test_phase3_races.py` | checkout, payment states, 2,000-round races |
| `test_phase4_recovery.py` | recovery, epochs, reconciler, cancellation fence |
| `test_heldout_contracts.py` | double release, replay expiry, safety boundary, hash mismatch |
| `test_mutants.py`, `test_infra_controls.py` | mutant/failpoint controls and named mutation teeth |
| `test_witness_roles.py` | independent payment witness privileges |
| `test_generator.py`, `test_allocator*.py`, `test_payment_provider.py` | deterministic world, planner, provider behavior |
| `test_health.py`, `test_checker_catalog.py` | health endpoint and checker teeth catalog |
