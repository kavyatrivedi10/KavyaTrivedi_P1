# Phase 1 evaluation

## Execution boundary

Execution stopped after Step 0 as required because Docker is unavailable in
this environment, so containerized PostgreSQL could not be started. No Step 1–10 verification result
below is represented as passed. The complete deferred runner is
[`scripts/verify_phase1.sh`](../scripts/verify_phase1.sh).

## Check evidence

| check | command run | result | evidence |
|---|---|---|---|
| Docker CLI | `docker --version` | NOT RUN: missing | `zsh: command not found: docker` |
| Docker Compose | `docker compose version` | NOT RUN: missing | `zsh: command not found: docker` |
| Python 3.12 command | `python --version` | NOT RUN: missing | `zsh: command not found: python` |
| Initial psycopg scan | `pip list \| grep -i psycopg` | FAIL | Only `psycopg2-binary 2.9.9` was installed; psycopg3 was absent. |
| Dependency installation | `python3 -m pip install "psycopg[binary]>=3.2,<4" "psycopg_pool>=3.2,<4" "hypothesis>=6.100,<7"` | PASS | pip installed `psycopg 3.3.9`, `psycopg-binary 3.3.9`, `psycopg_pool 3.3.3`, and `hypothesis 6.168.5`. |
| Step 1 boot and migration | `docker compose up --build -d` and psql schema inspection | NOT RUN | Docker unavailable; execution stopped after Step 0. |
| Step 1 health fanout/logs | 20 health curls and per-service logs | NOT RUN | Docker unavailable. |
| Step 2 determinism/seed/distribution | generator, `make seed`, psql counts | NOT RUN | Docker unavailable; no database execution. |
| Step 3 clean checker | `python -m harness.invariants` | NOT RUN | Containerized PostgreSQL could not be started and the Python 3.12 command is unavailable. |
| Step 4 checker teeth | adversarial pytest tests | NOT RUN | Execution stopped before Step 4. |
| Step 5 schema safety net | PostgreSQL rejection tests | NOT RUN | Execution stopped before Step 5. |
| Step 6 CAS smoke | `tests/test_row_cas_smoke.py` | NOT RUN | Execution stopped before Step 6. |
| Step 7 code review | grep and git evidence | NOT RUN | Execution stopped before Step 7. |
| Step 8 zero-skip gate | `make verify` | NOT RUN | Execution stopped before Step 8. |

## Raw Step 0 output

Command:

```text
docker --version; docker compose version; python --version; pip list | grep -i psycopg
```

Output:

```text
zsh:1: command not found: docker
zsh:1: command not found: docker
zsh:1: command not found: python
psycopg2-binary                                   2.9.9
```

Additional environment evidence:

```text
python3 --version
Python 3.10.2

python3 -m pip --version
pip 25.3 from /Library/Frameworks/Python.framework/Versions/3.10/lib/python3.10/site-packages/pip (python 3.10)
```

Dependency installation output:

```text
Successfully installed hypothesis-6.168.5 psycopg-3.3.9 psycopg-binary-3.3.9 psycopg_pool-3.3.3
```

Post-install package evidence:

```text
hypothesis 6.168.5
psycopg 3.3.9
psycopg-binary 3.3.9
psycopg-pool 3.3.3
pytest 9.0.2
pytest-asyncio 1.4.0
httpx 0.28.1
```

Verifier syntax check:

```text
bash -n scripts/verify_phase1.sh && echo 'bash -n scripts/verify_phase1.sh: PASS'
bash -n scripts/verify_phase1.sh: PASS
```

## Defects found and fixed

- The project metadata did not list `psycopg_pool` or Hypothesis, and used the
  psycopg pool extra rather than an explicit pool dependency. Fixed in the
  fallback changes; this is not evidence of a real-Postgres verification run.
- There was no end-to-end Phase 1 verification entrypoint. Added
  `scripts/verify_phase1.sh` and `make verify`; neither was executed here.

## Known gaps

| severity | gap |
|---|---|
| blocker | Docker/Compose/PostgreSQL boot, migration application, health fanout, seeding, checker, and concurrency evidence are all unexecuted. |
| blocker | The required Python 3.12 runtime is unavailable; only Python 3.10.2 exists. |
| should-fix | The deferred runner references the adversarial test files required by the task; those tests must be present and run on the target machine before Phase 1 can be accepted. |
| acceptable | The dependency installation and verifier scaffolding were completed, but they are not substitutes for real-Postgres evidence. |

## Rubric score

Scores are intentionally not awarded because the evidence-producing steps were
not executed. The prior design commit exists, but this evaluation does not
convert that fact into a verified score.

| rubric line | score | justification |
|---|---:|---|
| Names the hard core before coding starts | NOT SCORED | Requires Step 7 history/design evidence in this run. |
| Consistency model chosen on purpose, failure modes stated | NOT SCORED | Requires Step 7 document review in this run. |
| Checker has teeth | NOT SCORED | Step 4 was not run. |
| Schema is a safety net | NOT SCORED | Step 5 was not run against PostgreSQL. |
| Diagram matches reality | NOT SCORED | Step 1 boot inspection was not run. |

## Final verdict

**NOT READY FOR PHASE 2.** The blockers are the missing Docker runtime and
Python 3.12 runtime, plus the absence of executed PostgreSQL evidence for
Steps 1–8. Run `make verify` on a machine with those prerequisites; do not
advance based on this unevaluated state.
