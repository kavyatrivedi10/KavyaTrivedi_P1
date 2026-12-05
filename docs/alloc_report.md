# Allocation benchmark

Seed: `2026`; carts: `2000`; solvable: `1640`; brute-force samples: `944`.

| metric | value |
|---|---:|
| split rate | 0.00% |
| mean shipments DP / greedy | 1.323 / 1.328 |
| median shipments DP / greedy | 1.000 / 1.000 |
| mean distance DP / greedy | 70.977 / 72.518 |
| DP latency p50 / p95 / p99 ms | 4.713 / 8.098 / 8.462 |
| greedy latency p50 / p95 / p99 ms | 10.856 / 20.382 / 20.798 |
| brute latency p50 / p95 / p99 ms | 4.569 / 5.367 / 5.550 |
| proven optimal | 100.00% |
| DP strictly beats greedy on shipments | 8 (0.49%) |
| DP strictly beats greedy on distance | 59 (3.60%) |
