# Allocation benchmark

Seed: `1`; carts: `200`; solvable: `171`; brute-force samples: `88`.

| metric | value |
|---|---:|
| split rate | 0.00% |
| mean shipments nearest / greedy / exact ours | 2.480 / 1.433 / 1.421 |
| median shipments nearest / greedy / exact ours | 2.000 / 1.000 / 1.000 |
| mean distance nearest / greedy / exact ours | 100.705 / 81.994 / 79.510 |
| DP latency p50 / p95 / p99 ms | 4.872 / 8.099 / 8.328 |
| greedy latency p50 / p95 / p99 ms | 11.541 / 20.218 / 20.520 |
| nearest latency p50 / p95 / p99 ms | 0.692 / 0.826 / 0.894 |
| brute latency p50 / p95 / p99 ms | 4.644 / 5.305 / 5.453 |
| proven optimal | 100.00% |
| DP strictly beats greedy on shipments | 2 (1.17%) |
| DP strictly beats greedy on distance | 12 (7.02%) |
| exact ours <= nearest on shipments | 171 (100.00%) |

## Worked example: W1/S7/W2

Cart: `SKU-A x2`, `SKU-B x2`; W1 has A, W2 has B, and S7 has both.

- nearest-node-per-line: `2` shipments
- standard set-cover greedy: `1` shipments
- exact ours: `1` shipments

The exact plan and standard greedy both choose S7; the independent nearest-line baseline splits across W1/W2.
