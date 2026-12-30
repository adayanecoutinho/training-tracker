---
description: "The syncs and the weekly report stop using the admin role: treino_sync reads and writes only the tables of the sync, cannot change canonical names, and deletes only sets. Backups stay the protection against data loss."
---

# 0017. A limited database role for the syncs and the report

Status: accepted, 2026-12-26; in production since 2026-12-26. Follows [0002](0002-idempotent-incremental-sync.md) (what the sync writes), [0003](0003-canonical-exercise-aliases.md) (canonical names change only after human review), [0005](0005-scheduled-job-external-health-check.md) (the scheduled jobs), and [0006](0006-read-only-mcp-server.md) and [0015](0015-painel-de-evolucao.md) (one role per consumer).

## Context

The chat and the dashboard have their own read-only roles. The scheduled syncs and the weekly report still connect with the admin role in `DATABASE_URL`. An error in that code, or a leak of that URL, could drop tables, create roles or read every table.

## Decision

1. **One role, `treino_sync`,** for the Hevy sync, the Strava sync and the weekly report: `LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT`. The dashboard keeps `treino_painel`, and the chat keeps `treino_mcp`.
2. **Every grant is listed** in migration `20261226120000`, never `GRANT ALL`:

   | Object | Rights |
   |---|---|
   | `exercises` | `SELECT`, `INSERT`, and `UPDATE` only on `name`, `primary_muscle`, `secondary_muscles`, `equipment` |
   | `exercise_hevy_templates`, `workouts`, `cardio_sessions`, `sync_state` | `SELECT`, `INSERT`, `UPDATE` |
   | `sets` | `SELECT`, `INSERT`, `UPDATE`, `DELETE` |
   | `v_session_summary`, `v_weekly_cardio`, `v_exercise_progression` | `SELECT` |
   | schema `public` | `USAGE` |

3. **`canonical_name` is not in the `UPDATE`.** The sync may set it when it creates an exercise; only `treino aliases apply` changes it later (0003).
4. **No temporary tables, by an explicit revoke.** `PUBLIC` already lost `TEMPORARY` (0015). Roles belong to the whole server, so in a new database that older migration would give the right back to a `treino_sync` that already exists.
5. **Session settings.** `statement_timeout` is 60 seconds. There is no read-only default, because the role writes, and no `idle_in_transaction_session_timeout`, because the Hevy sync keeps its transaction open while it downloads the events.
6. **The password leaves the client as a SCRAM verifier.** `treino setup sync-role` hashes it first: a failed `ALTER ROLE` writes the whole statement to the server log.
7. **Admin work uses the admin URL for one run only:** migrations, the first load, imports, `treino aliases apply`, `treino verify` and the `treino setup *-role` commands ([deploy-painel.md](../deploy-painel.md#limited-role-for-the-syncs-and-the-report-adr-0017)).

## Alternatives considered

- **Keep the admin role.** Rejected: the jobs run unattended and need a small part of its rights.
- **One role for each sync and one for the report.** Rejected for now: three passwords for code that runs in the same container.
- **Grant `body_metrics` too, so that the first load can use this role.** Rejected: only the import of the backup writes there, and it runs once.

## Consequences

- **This is not protection against data loss.** The role can still delete every set and mark every workout as removed, because the sync needs both rights. The backup stays the protection.
- The first load and the imports run with the admin role. A Hevy sync without `hevy_events_since` imports the local backup, and `treino import-hevy` does the same: with this role, both fail and write nothing when the backup has body measurements.
- A sync that starts to use another table or column needs a new grant. `SyncRoleTests` in `tests/test_database.py` runs both syncs and the report with the role, so CI shows the missing right. It also compares what the role can do, rights from `PUBLIC` included, with the list above.
- Since 2026-12-29 the Hevy sync also fills empty `primary_muscle`, `secondary_muscles` and `equipment` from the Hevy catalogue (0002). The grants above already cover it.
- Writing a new workout or set with this role has not been seen in production yet: Hevy had no new event, so for now only the database tests cover it.
- Like any role, `treino_sync` can change its own password and its own session settings, so the timeout is a guard against mistakes, not against an attacker.
