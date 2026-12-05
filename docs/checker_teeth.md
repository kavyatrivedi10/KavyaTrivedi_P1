# Checker teeth map

| check | teeth test |
|---|---|
| I1 | `tests/test_checker_teeth.py::test_i1_fails_on_identity_corruption` |
| I2 | `tests/test_checker_teeth.py::test_i2_fails_on_negative_counter` |
| I3 | `tests/test_checker_teeth.py::test_i3_reverse_catches_move_missed_by_i1` |
| I4 | `tests/test_checker_teeth.py::test_i4_fails_for_active_line_without_reserved_stock` |
| I5 | `tests/test_checker_teeth.py::test_i5_fails_for_confirmed_line_without_sold_stock` |
| I6 | `tests/test_checker_phase2.py::test_i6_has_teeth_for_leaked_expired_held` |
| I7 | `tests/test_checker_phase2.py::test_i7_has_teeth_for_reservation_without_ledger` |
| I8 | `tests/test_checker_phase5.py::test_i8_fails_when_available_is_below_safety` |
| J1 | `tests/test_checker_phase2.py::test_j1_has_teeth_for_fabricated_plentiful_409` |
| J2 | `tests/test_checker_phase2.py::test_j2_has_teeth_for_runtime_error_event` |
| M1 | `tests/test_checker_phase3.py::test_m1_fails_for_provider_charge_without_order` |
| M2 | `tests/test_checker_phase3.py::test_m2_fails_for_duplicate_provider_ref` |
| M3 | `tests/test_checker_phase3.py::test_m3_fails_for_random_payment_reference` |
| M4 | `tests/test_checker_phase5.py::test_m4_rejects_witness_amount_corruption` |
| O1 | `tests/test_checker_phase3.py::test_o1_fails_for_confirmed_order_without_commit` |
| O2 | `tests/test_checker_phase3.py::test_o2_fails_for_stuck_saga` |
| O3 | `tests/test_phase4_recovery.py::test_checker_has_a_named_duplicate_takeover_invariant` |
| A1 | `tests/test_checker_phase3.py::test_a1_fails_for_plan_below_safety` |

