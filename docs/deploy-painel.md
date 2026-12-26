---
description: "Deploy note for ADR 0015: tailnet, ACL both ways, neutral name, Tailscale Serve without Funnel, job variables, health check and the gateway allow-list for the evolution dashboard, and the limited database role of the syncs (ADR 0017)."
---

# Deploy: evolution dashboard (ADR 0015)

Handoff to Infra and DevOps and to the gateway repository. The code is `painel.py`, `treino job painel` and migration `20261214120000` (see [como-funciona.md](como-funciona.md)); nothing below is automated here. Placeholders in `<angle brackets>` stand for real values, which never go into a repository. The page holds real health data: it never goes to git, a pull request, a log or a public host.

## Database and job on the server

1. **Migrations, applied by hand.** In production, Infra and DevOps apply each migration by hand with the admin role, after a `pg_dump` and the owner's yes: the deploy platform has no pre- or post-deploy step and the container never calls `treino init-db`. Never run `treino init-db` in production: its `local_schema_migrations` table there is behind the recent migrations, so it would apply again the ones already applied by hand. (`treino init-db` or `supabase migration up` are for a local or new database only.) `20261214120000` adds the daily views, the freshness view, the `treino_painel` role and the new `treino_mcp` grants. `20261214125000` revokes every right of `anon`, `authenticated` and `service_role` on the tables and views of `public`, old ones included, and their default privileges: nothing here uses the Supabase data API. `20261214130000` applies to the **whole database**: it revokes `TEMPORARY` from `PUBLIC` and grants it back to every role without superuser that had it, except `treino_mcp` and `treino_painel`; roles created later get no TEMP from `PUBLIC`. Rollback of that one: `GRANT TEMPORARY ON DATABASE <db> TO PUBLIC;`.
2. **Role password.** Set `TREINO_PAINEL_PASSWORD` (at least 16 characters, from the password manager) only for one run of `treino setup painel-role` with the admin `DATABASE_URL`. Never store it next to the job.
3. **App variables.** Add `TREINO_PAINEL_DATABASE_URL=postgresql://treino_painel:<password>@<host>:<port>/<db>` and `HEALTHCHECK_URL_PAINEL=<ping-url>` to the app's variables on the deploy platform (Coolify), never to a file in git. The page never falls back to `DATABASE_URL`.
4. **Same task, after the sync.** Run `treino job painel` right after `treino job sync`, in the same scheduled task. Create one more check in the health check service for it, with the same period and grace as the sync.
5. **Output folder.** The page goes to `data/painel/index.html` under the project root (`TREINO_ROOT`, `/app` in the image). In the container, bind-mount a host folder `<painel-host-dir>` at `/app/data/painel`, outside the vault, owned by the container user (uid 10001), mode 700. The file is written with mode 600 and replaced atomically; it needs no backup.
6. **Cycle note (amendment 2).** Mount read-only a **folder** that contains the current-cycle note (the existing vault mount serves), never the note file alone: the sync writes the note to a new file and renames it, and a bind mount of a single file stays on the old inode, so the page would read a stale note without an error. Then add `TREINO_PAINEL_CYCLE_NOTE=<mounted-folder>/<current-cycle-note>.md` to the same app variables: the path of the note file inside that folder. The path may have spaces and is used whole; do not quote or split it in the app variable. Unset, missing or with an invalid block, the page is still written, with only days in the calendar, and stderr says the state (never the path).
7. **Weekly volume note (amendment 2).** In the same read-only folder mount (never the file alone, for the same rename reason), add `TREINO_PAINEL_VOLUME_NOTE=<mounted-folder>/<weekly-volume-note>.md` to the app variables. The note holds one flat key per muscle, `meta_series_<muscle>: <positive integer>`, in its front matter. Unset, missing, without keys or with an invalid block, the grid shows only the sets and stderr says the state (never the path).
8. **Living plan (amendment 3).** Mount read-only the **folder** of the training agent (`TREINO_AGENT_DIR`, ADR 0013) that holds `Plano do ciclo.md`, never the file alone (the agent writes it by rename). Add `TREINO_PAINEL_LIVING_PLAN=<mounted-agent-folder>/Plano do ciclo.md` to the app variables, used whole, unquoted. Only the section under `## Proposta para o próximo treino` reaches the page. Unset, missing or without that section, the cycle block says no proposal is recorded and stderr says the state (never the path or the text).
9. **Grant for the cycle (amendment 2), applied by hand.** Migration `20261217120000` does not run on deploy. After the merge, apply it by hand like the others (step 1): `GRANT SELECT (date, seq, source, routine_id) ON public.v_session_routine TO treino_painel;`. Rollback: `REVOKE SELECT (date, seq, source, routine_id) ON public.v_session_routine FROM treino_painel;`. Without it, the page shows only days and stderr says `unavailable`.
10. **Staleness.** The job pings `/fail` when it crashes and also when the last successful Hevy sync is more than two days old; the page is still written and shows a warning. The log has only the row count.

## Tailnet (Infra)

1. **Join.** Join the server to the tailnet with a neutral machine name: nothing about training or health (no "treino", no "saude"), because the Serve certificate goes to the public Certificate Transparency logs. Disable node key expiry and tag it `tag:server`.
2. **ACL both ways.** In the policy file, delete the default rule that accepts `*` to `*:*`, declare `tag:server` in `tagOwners` (owner only), and allow only the owner's devices to `tag:server:<painel-port>`. `tag:server` gets no rule as a source, so the server reaches none of her devices. Add a `tests` block, which Tailscale runs on every save: `{"src": "<owner>", "accept": ["tag:server:<painel-port>"], "deny": ["tag:server:22", "tag:server:443", "tag:server:5432", "tag:server:58321", "tag:server:58322"]}` and `{"src": "tag:server", "deny": ["<owner-device>:22", "<owner-device>:443"]}`.
3. **Serve, never Funnel.** Turn on MagicDNS and HTTPS certificates for the tailnet. `tailscale serve --bg --https=<painel-port> <painel-host-dir>` serves the folder over HTTPS on the tailnet name. The command's default port is 443, which a reverse proxy on the same host usually takes; on a port of its own, the dashboard does not compete with the proxy, even when the proxy restarts. If the folder was already served on 443, turn that off with `tailscale serve --https=443 off`: `--bg` keeps it across restarts. Do not give `tag:server` the `funnel` node attribute in `nodeAttrs`, so Funnel is impossible by policy, and `tailscale funnel status` shows nothing. No proxy label, no public DNS name, no public port.
4. **Phone.** The owner installs the Tailscale app, opens `https://<machine-name>.<tailnet>.ts.net:<painel-port>/`, and saves it to the home screen.

## Gateway (other repository)

Order: the migration above, then an MCP service image with `period_totals`, then the gateway. Without the migration's grants the tool answers `database query failed`; a gateway that lists a tool its backend does not offer refuses to start.

1. **Tools.** Add `period_totals` to `[backends.training].tools`.
2. **`tool_scopes`.** No entry: the tool inherits the `training:read` default, which is what it needs. No new scope.
3. **Allowlist.** Add the public name `training_period_totals` to the `claude` client, then restart the gateway.

## Limited role for the syncs and the report (ADR 0017)

`treino job sync` and `treino job relatorio` read `DATABASE_URL`. This changes it from the admin role to `treino_sync`; the dashboard keeps `TREINO_PAINEL_DATABASE_URL`. The reasons and the exact rights are in [ADR 0017](adr/0017-limited-role-for-the-syncs.md).

1. **Migration, applied by hand.** First check that the role does not exist: `SELECT 1 FROM pg_roles WHERE rolname = 'treino_sync';` returns no row. The migration keeps an existing role and does not remove its attributes or memberships. Then apply `20261226120000_sync_role.sql` with the admin role, after a `pg_dump` and the owner's yes, like the others (first section, step 1). It must come after `20261214130000`.
2. **Check before the change.** `SELECT has_database_privilege('treino_sync', current_database(), 'TEMPORARY');` returns `f`, and `SELECT 1 FROM sync_state WHERE key = 'hevy_events_since';` returns one row. Without that cursor, the Hevy sync imports the local backup, and that first load runs with the admin URL. Then check row-level security (RLS):

   ```sql
   SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relrowsecurity;
   ```

   None of the six tables of the sync (`exercises`, `exercise_hevy_templates`, `workouts`, `sets`, `cardio_sessions`, `sync_state`) may appear. If one does, stop the change until there is a decision about its policy. The migrations do not turn RLS on, but it may have been turned on outside them, and then the role would read zero rows without an error, which the cursor query above does not show when the admin role runs it.
3. **Role password.** Set `TREINO_SYNC_PASSWORD` (at least 16 characters, from the password manager) only for one run of `treino setup sync-role` with the admin `DATABASE_URL`. The command sends a SCRAM verifier, never the password itself.
4. **App variable.** Change `DATABASE_URL` to `postgresql://treino_sync:<password>@<host>:<port>/<db>` in the app's variables, then run `treino job sync`, `treino job painel` and `treino job relatorio` once.
5. **Admin work from then on.** The first load, `treino import-hevy`, `treino import-obsidian`, `treino aliases apply`, `treino verify` and the `treino setup *-role` commands use the admin URL. Give it to that one run only (`DATABASE_URL=<admin-url> treino aliases apply`, typed so that it stays out of the shell history), never in the app's variables.
6. **Rollback.** Put the former `DATABASE_URL` back first. Then, with a superuser in the same database: `DROP OWNED BY treino_sync; DROP ROLE treino_sync;`. A role that has only `CREATEROLE` cannot run the `DROP OWNED BY`. The role owns no object, so this removes only its grants.

The role can still delete every set and mark workouts as removed. The database backup stays the protection against data loss.

## Check after deploy

- From a device outside the tailnet, the machine name does not resolve and the server answers nothing on `<painel-port>`.
- From the server, a TCP connect (`nc -vz -w 3 <owner-device> 22` and `443`) to each of her devices fails. Do not rely on `tailscale ping` alone: it can answer at the Tailscale layer without going through the packet filter.
- From her phone, over the tailnet name, TCP 22, 443, 5432, 58321, 58322 and 58323 and the gateway's port do not answer; only `<painel-port>` does.
- From the owner's phone, the page opens, every screen shows "Dados até <date>", and the browser's network log shows no request to any other host.
- With the Hevy sync stopped for three days, the `painel` check goes to failure; after a good sync and job run, it is green again.
- With `training:read`, `tools/list` in the chat shows `training_period_totals`, and its totals for the last 30 days match screen 1 of the page.
