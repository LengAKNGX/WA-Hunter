# `lenga.com.cn` migration plan

This records the migration used to turn the existing lightweight OJ into the
hosted WA Hunter service. Production switched successfully on 2026-10-02;
the sequence below remains the rollback and maintenance reference.

## Existing foundation

The current service already provides the expensive security and infrastructure
pieces needed by WA Hunter:

- Nginx with HTTPS and the required ICP footer;
- registration, login, CSRF protection, and secure session cookies;
- SQLite persistence;
- C17, C++17, and Python compilation;
- a low-privilege systemd service account;
- Firejail execution with no network, dropped capabilities, process/file limits,
  private temporary directories, and a dedicated executable job root.

The existing problem-list interface and fixed hidden test cases are not central
to the new product and may be removed after migration.

## Target user flow

```text
Landing page
    |
register / log in
    |
new hunt: problem URL + solution.cpp + brute.cpp + bounded config
    |
queued job (global concurrency = 1)
    |
compile both programs in Firejail
    |
generate -> execute -> compare -> update strategy
    |
minimize the first mismatch
    |
private result page: report + counterexample
    |
administrator marks the ¥1 delivery as confirmed
```

## Database migration

Keep `users` and `sessions`. Back up the database before every schema change.
Add a `hunts` table containing:

- owner user ID and timestamps;
- optional public problem URL;
- candidate and oracle C++ source;
- bounded generation parameters and seed;
- `queued`, `running`, `found`, `not_found`, or `failed` status;
- selected strategy and iteration count;
- original and minimized cases;
- both program outputs and execution statuses;
- a short error field;
- delivery state (`unconfirmed` or `paid`) and `paid_at`.

Results and source must be visible only to their owner and administrators.
Public GitHub Issues should remain an alternative only for code the requester
has deliberately chosen to publish.

## Current web and worker topology

The current server process starts one daemon worker thread and serves HTTP
requests with `ThreadedServer`. That worker claims one queued task at a time.
Do not launch multiple copies of the application against the same queue unless
the worker is first split into a separately coordinated service. Each job uses
a fresh directory under the dedicated job root.

Keep the current isolation controls on every compilation and execution:

- Firejail `--net=none`, `--private`, `--private-dev`, `--private-tmp`,
  `--noroot`, dropped capabilities, seccomp, and no-new-privileges;
- explicit blacklists for the application database, `/root`, SSH material, and
  unrelated service directories;
- compilation and execution CPU/wall-clock limits;
- memory, output, file-size, open-file, and process-count limits;
- a maximum source size, `t` and per-group `n`, total values, iteration budget,
  and queue length;
- automatic cleanup whether a job succeeds, fails, or times out.

Do not expose a general shell, arbitrary compiler flags, custom execution
commands, filesystem inputs, or network access.

## Recommended public MVP limits

- language: C++17 only;
- input model: one array or `t` arrays (`t`, then each `n` and its integers);
- `1 <= t <= 100`;
- `1 <= n <= 100000`;
- `max_t * max_n <= 100000`;
- `iterations * max_t * max_n <= 1000000`;
- at most 100 initial cases per hunt;
- at most 100 minimization attempts;
- at most one running job and five queued jobs globally;
- one active hunt per user;
- candidate/oracle source at most 64 KiB each;
- execution timeout at most one second per program;
- stdout retained up to 1 MiB per program and stderr up to 16 KiB.

`MAX_GENERATED_VALUES` budgets the number of generated array elements, not the
algorithmic runtime of user-supplied C++. The one-second execution timeout and
system resource limits remain necessary, especially for a brute-force Oracle.

## Safe migration sequence

1. Put the current service into a short maintenance window.
2. Copy the application, database, systemd unit, Nginx config, and job-sandbox
   scripts to a timestamped backup directory outside the web root.
3. Verify the backup file list and SQLite integrity before changing anything.
4. Add the new schema without deleting existing users or submissions.
5. Deploy `app.py` and `core.py` together as the current single-process web
   application with one in-process worker.
6. Test compilation, candidate/oracle execution, timeouts, output limits, and
   filesystem/network isolation from the worker's own systemd namespace.
7. Test one known-correct pair and the repository's known-buggy demo.
8. Switch the home page to WA Hunter and retain the old OJ at a temporary
   administrator-only route during the observation period.
9. After the new service is verified and the backup is recoverable, remove old
   problem and submission UI if desired. Database deletion is optional and
   should be a separate, deliberate step.

## Release acceptance

The repository CI runs the unit suite, the correct C++ example, and a
multi-group state-leak regression. The WSGI integration tests exercise manual
submission through queue processing, private access, payment unlock, and
downloads with the compiler and process runner stubbed at the execution
boundary. They do not validate Firejail or the production systemd namespace.

Before a production release, run the known-correct and known-buggy examples
from the deployed Linux service account and verify that the job directory is
removed afterwards. Confirm that the compiled programs cannot access network,
database, secrets, unrelated files, or exceed CPU, memory, process, output,
and wall-clock limits. Test service restart recovery from both `running` and
`oracle_running`, inspect the SQLite backup, and rehearse rollback. Record the
results and deployed revision in the release log.

Review the installed systemd unit in the same release check. In particular,
`NoNewPrivileges=false` is currently set alongside Firejail. Verify why the
installed Firejail build requires this setting, which account and executable
permissions it relies on, and that the web process cannot use that permission
to weaken job isolation. Do not change the setting without repeating the
Firejail acceptance checks.

The local development session on 2026-12-13 ran on Windows and had no installed
WSL distribution or reachable production host. Linux Firejail and systemd
acceptance therefore remains pending and is not implied by the passing local
tests.

## Rollback condition

If login, queue processing, sandboxing, or the known demo fails after the
switch, restore the previous application and systemd unit, point Nginx back to
the old process, and retain the new database tables for diagnosis. A failed
migration must never be “fixed” by weakening Firejail or service isolation.
