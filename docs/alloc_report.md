# Allocation benchmark

Seed: `2026`; carts: `2000`; solvable: `1640`; brute-force samples: `944`.

| metric | value |
|---|---:|
| split rate | 0.00% |
| mean shipments DP / greedy | 1.323 / 1.328 |
| median shipments DP / greedy | 1.000 / 1.000 |
| mean distance DP / greedy | 70.977 / 72.518 |
| DP latency p50 / p95 / p99 ms | 5.459 / 11.419 / 15.565 |
| greedy latency p50 / p95 / p99 ms | 12.634 / 27.442 / 37.731 |
| brute latency p50 / p95 / p99 ms | 5.057 / 8.326 / 11.441 |
| proven optimal | 100.00% |
| DP strictly beats greedy on shipments | 8 (0.49%) |
| DP strictly beats greedy on distance | 59 (3.60%) |
