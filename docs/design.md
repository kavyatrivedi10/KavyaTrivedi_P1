# Design

## Status

This commit establishes the package, test, and container boundaries. Business
operations and migrations are intentionally not implemented yet.

## Architecture

```text
client
  |
  v
nginx ---> FastAPI (stateless replica image)
              |
              v
        PostgreSQL 16
```

The repository currently contains one FastAPI health endpoint and an empty
module boundary for the allocator, infrastructure helpers, workers, SQL
migrations, and invariant-test harness. Future contended operations must use
PostgreSQL row-level compare-and-set updates under READ COMMITTED and commit
their stock ledger entry with the stock mutation.

## Decisions

- The initial repository is a nested Git repository because the supplied
  workspace directory was empty but located inside an unrelated parent
  checkout; commits are scoped to this directory.
- The first runnable surface is `/healthz`; it has no database dependency so
  the skeleton can be checked before migrations and connection wiring exist.
- The compose file uses one API service as the replica image template. Scaling
  that service is the intended path to multiple identical replicas.
