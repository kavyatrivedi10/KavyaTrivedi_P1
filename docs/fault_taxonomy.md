# Fault taxonomy

| fault | injector | named detection | evidence/status |
|---|---|---|---|
| kill -9 replica | `harness.supervisor.py` | I1-I8, O2/O3 | IMPLEMENTED; zombie and failpoint evidence |
| failpoint crash | `app/infra/failpoints.py` | I3/I7/O2 | IMPLEMENTED; nine-point matrix |
| recovery crash | `FAILPOINT=during_recovery_resume` | O2/O3/M1 | IMPLEMENTED; H1 200 iterations |
| zombie pause | supervisor SIGSTOP/SIGCONT | epoch fence, M1, O2 | IMPLEMENTED; H4/H6 |
| clock skew | `APP_CLOCK_EXPIRY` mutation | I6 | IMPLEMENTED; H8 |
| DB blackhole | `harness/tcp_proxy.py` | O2/O3 and full checker | IMPLEMENTED; partition seed 9400 |
| payment timeout/late answer | mock provider modes | M1/M4/O1/O2 | IMPLEMENTED; adversarial modes |
| restart delay | supervisor restart schedule | O2/O3 | IMPLEMENTED in chaos runner |
| fsync loss/disk corruption | none | none | CUT; remaining risk is storage durability outside the process harness |
| PostgreSQL crash/failover | none | none | CUT; remaining risk is HA/failover behavior |
| replica-to-provider network partition | no dedicated proxy path | M1/O2 | CUT; remaining risk is a provider network partition distinct from DB partition |
| multi-region partition | none | none | CUT; cross-region ordering is not modeled |
| hot-SKU sharding | none | none | CUT; one `(sku,node)` row can remain a hotspot |
