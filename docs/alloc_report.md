# Allocation benchmark

Seed: `7`; carts: `2000`; solvable: `1673`; brute-force samples: `883`.

| metric | value |
|---|---:|
| split rate | 0.00% |
| mean shipments DP / greedy | 1.394 / 1.872 |
| median shipments DP / greedy | 1.000 / 2.000 |
| mean distance DP / greedy | 79.732 / 90.551 |
| DP latency p50 / p95 / p99 ms | 5.201 / 8.272 / 8.578 |
| greedy latency p50 / p95 / p99 ms | 1.214 / 1.375 / 1.527 |
| brute latency p50 / p95 / p99 ms | 4.589 / 5.406 / 5.562 |
| proven optimal | 100.00% |
| DP strictly beats greedy on shipments | 704 (42.08%) |
| DP strictly beats greedy on distance | 605 (36.16%) |
