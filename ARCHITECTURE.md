# Architecture

Where each number comes from, and who can read or write what. The reasons are in [Key decisions](docs/decisions.md), and every decision in full is in [docs/adr](docs/adr/README.md).

## Context

The owner logs workouts in the apps they already use. training-tracker collects them, and answers questions through a chat or a private page.

<div class="diagram not-content" data-pagefind-ignore tabindex="0" role="region" aria-label="Context diagram">

```mermaid
---
config:
  theme: base
  fontFamily: "Segoe UI, Arial, sans-serif"
  themeVariables:
    fontFamily: "Segoe UI, Arial, sans-serif"
    fontSize: "15px"
    primaryColor: "#f1f5f9"
    primaryBorderColor: "#334155"
    primaryTextColor: "#0f172a"
    lineColor: "#64748b"
    clusterBkg: "#f8fafc"
    clusterBorder: "#94a3b8"
    edgeLabelBackground: "#ffffff"
  flowchart:
    minNodeWidth: 80
    curve: basis
    nodeSpacing: 8
    rankSpacing: 40
    padding: 10
---
flowchart TB
  accTitle: Context
  accDescr: The owner logs strength workouts in Hevy and cardio in Strava. training-tracker reads both APIs, old Obsidian logs and the training notes. The owner asks questions in the Claude app, which reaches training-tracker only through mcp-gateway. The owner also opens a private dashboard. training-tracker can send one approved routine back to Hevy, and reports each scheduled run to a health check service.
  owner(["<b>Owner</b><br/>the only user"]):::ext
  claude["<b>Claude app</b>"]:::ext
  gw["<b>mcp-gateway</b><br/>login, scopes,<br/>allowlist"]:::ext
  tt["<b>training-tracker</b><br/>sync, views,<br/>MCP server,<br/>dashboard"]:::core
  hevy["<b>Hevy</b><br/>strength<br/>workouts"]:::ext
  strava["<b>Strava</b><br/>cardio"]:::ext
  notes["<b>Obsidian</b><br/>old logs,<br/>training notes"]:::ext
  hc["<b>Health check</b><br/>alerts when a<br/>run is missed"]:::ext

  owner == "asks,<br/>approves" ==> claude
  claude == "MCP,<br/>OAuth" ==> gw
  gw == "MCP + signed<br/>assertion" ==> tt
  owner -- "opens the<br/>dashboard" --> tt
  tt == "reads workouts,<br/>sends approved<br/>routines" ==> hevy
  tt -- "reads<br/>activities" --> strava
  tt -- "reads" --> notes
  tt -. "start, ok<br/>or fail" .-> hc

  classDef ext fill:#e2e8f0,stroke:#475569,stroke-width:1.5px,color:#0f172a
  classDef core fill:#f0fdfa,stroke:#0f766e,stroke-width:1.5px,color:#134e4a
  classDef sec fill:#fff1f2,stroke:#be123c,stroke-width:1.5px,color:#4c0519
  classDef store fill:#eef2ff,stroke:#4338ca,stroke-width:1.5px,color:#1e1b4b
```

</div>

The login, the access rules for each client and the audit log belong to [mcp-gateway](https://github.com/adayanecoutinho/mcp-gateway/blob/main/ARCHITECTURE.md).

## Containers

<div class="diagram not-content" data-pagefind-ignore tabindex="0" role="region" aria-label="Containers diagram">

```mermaid
---
config:
  theme: base
  fontFamily: "Segoe UI, Arial, sans-serif"
  themeVariables:
    fontFamily: "Segoe UI, Arial, sans-serif"
    fontSize: "15px"
    primaryColor: "#f1f5f9"
    primaryBorderColor: "#334155"
    primaryTextColor: "#0f172a"
    lineColor: "#64748b"
    clusterBkg: "#f8fafc"
    clusterBorder: "#94a3b8"
    edgeLabelBackground: "#ffffff"
  flowchart:
    minNodeWidth: 80
    curve: basis
    nodeSpacing: 8
    rankSpacing: 40
    padding: 10
---
flowchart TB
  accTitle: Containers
  accDescr: One Python package runs as a scheduled job and as an MCP server. The job writes to Postgres and then renders a static dashboard page with a role that can only read views. The MCP server reads views with its own role and reads the notes. Its two write paths are the agent folder and one approved Hevy routine, with a snapshot of the old routine saved first.
  src["<b>Hevy, Strava</b><br/>APIs"]:::ext
  gw["<b>mcp-gateway</b>"]:::ext

  subgraph sys["training-tracker package"]
    job["<b>Scheduled job</b><br/>treino job:<br/>sync, dashboard"]:::core
    mcp["<b>MCP server</b><br/>checks every<br/>request"]:::sec
    pg[("<b>Postgres</b><br/>tables and views")]:::store
    page["<b>Dashboard</b><br/>one HTML file,<br/>no JavaScript"]:::core
    vault[("<b>Training notes</b><br/>read-only")]:::store
    agent[("<b>Agent folder,<br/>snapshots</b><br/>only writable<br/>folders")]:::store
  end
  hevy["<b>Hevy</b><br/>routines"]:::ext

  src == "HTTPS,<br/>read" ==> job
  gw == "HTTP +<br/>signed assertion" ==> mcp
  job ==> pg
  job -- "reads views,<br/>writes page" --> page
  mcp == "views<br/>only" ==> pg
  mcp --> vault
  mcp --> agent
  mcp -- "one approved<br/>routine" --> hevy

  classDef ext fill:#e2e8f0,stroke:#475569,stroke-width:1.5px,color:#0f172a
  classDef core fill:#f0fdfa,stroke:#0f766e,stroke-width:1.5px,color:#134e4a
  classDef sec fill:#fff1f2,stroke:#be123c,stroke-width:1.5px,color:#4c0519
  classDef store fill:#eef2ff,stroke:#4338ca,stroke-width:1.5px,color:#1e1b4b
  style sys fill:#fffbeb,stroke:#b45309,stroke-width:1.5px,stroke-dasharray:6 4,color:#78350f
```

</div>

The weekly report and the local connection over stdio are left out. The dashboard also reads three notes, not shown: the current cycle, the weekly targets and the agent's plan.

## Components

The code is the `treino_evolucao` package in `src/treino_evolucao/`; the module names below are files in that package. `cli.py` is the single entry point (`treino <subcommand>`), and the scripts with the same names at the repository root are thin wrappers kept during the transition.

| Component | Files | Role |
|---|---|---|
| Entry point | `cli.py`, `pyproject.toml` | `treino` command: one subcommand per job, shared argument parsing, error output and exit codes (0 ok, 1 failure, 2 usage). |
| Source clients | `hevy.py`, `strava_client.py`, `strava_auth.py`, `obsidian_parser.py` | Read-only access to the Hevy API, the Strava API (OAuth on loopback, auto refresh, rate-limit aware) and the Obsidian markdown logs. |
| Configuration | `env.py`, `db.py`, `history_config.py` | Load `.env` with the stdlib; connect to Postgres through `DATABASE_URL`; define the start of comparable history (`TRAINING_HISTORY_START`). |
| Importers | `dump.py`, `import_hevy.py`, `sync.py`, `sync_strava.py`, `import_obsidian.py` | Full backup, incremental sync and log import, all idempotent. |
| Exercise catalogue | `canonical_aliases.py`, `generate_aliases.py`, `exercise_aliases.csv`, `apply_aliases.py` | Map every source name to one canonical exercise after human review. The CSV in the repository has only the demo names; `EXERCISE_ALIASES_FILE` points to the reviewed file, outside the repository. |
| Storage and analytics | `supabase/migrations/*.sql`, `init_db.py` | Tables plus the views `v_session_summary`, `v_weekly_volume_by_muscle`, `v_exercise_progression`, `v_weekly_cardio`, and the daily views of ADR 0015 (`v_daily_volume_by_muscle`, which holds the muscle weighting rule and is summed by the weekly view, `v_daily_exercise_volume`, `v_daily_cardio_by_sport`). |
| Verification | `verify.py` | Recompute view results independently and compare. |
| Reports | `report.py`, `load_steps.py` | Descriptive weekly report and observed load steps per exercise. No recommendations. |
| Dashboard | `painel.py`, `painel_role.py` | `treino painel`: one static HTML page with inline SVG and CSS and no JavaScript, written atomically. It reads views with its own read-only role, `treino_painel`, and three notes: the current cycle, the weekly volume targets and the agent's living plan ([ADR 0015](docs/adr/0015-painel-de-evolucao.md)). |
| Scheduling | `job.py`, `sync_role.py`, `Dockerfile` | Run the `sync`, `painel` and `relatorio` jobs and ping an external health check. The syncs and the report have a limited database role of their own, `treino_sync` ([ADR 0017](docs/adr/0017-limited-role-for-the-syncs.md), accepted, in production since 2026-12-26). |
| MCP server | `mcp_server.py`, `mcp_data.py`, `mcp_notes.py`, `mcp_cycle.py`, `mcp_role.py` | `treino mcp`: MCP server, read-only over stdio; the write tools below exist only on `--http`. Tools over the SQL views and a computed cycle state (ADR 0010), through the `treino_mcp` role; every Markdown note of the training vault as a resource (ADR 0011). No prompt, no persona, and no port over stdio. |
| Internal HTTP | `mcp_server.py`, `mcp_identity.py` | `treino mcp --http`: the same server over stateless Streamable HTTP on an internal port, for the gateway only; every request needs the gateway's signed assertion (ADR 0012). |
| Agent notes | `mcp_agent_notes.py` | Only on `--http` and only with `training:write`: the agent writes its living plan and records in the agent folder, mounted on the server and pulled one way to the owner's machine (ADR 0013). |
| Hevy routines | `mcp_hevy.py` | Only on `--http`, only with `TREINO_HEVY_WRITE_KEY` and only with the `training:hevy:*` scopes: list, read, preview and send one routine the owner approved in the chat, through a client limited to six Hevy routes, with a snapshot before every update (ADR 0014). |
| Coach (history) | `agents/coach.md` | Former prompt of an external coach bot. Not used: a chat gets context, not a persona ([ADR 0007](docs/adr/0007-no-coach-prompt.md)). |

## Data flow

<div class="diagram not-content" data-pagefind-ignore tabindex="0" role="region" aria-label="Data model and flow diagram">

```mermaid
---
config:
  theme: base
  fontFamily: "Segoe UI, Arial, sans-serif"
  themeVariables:
    fontFamily: "Segoe UI, Arial, sans-serif"
    fontSize: "15px"
    primaryColor: "#f1f5f9"
    primaryBorderColor: "#334155"
    primaryTextColor: "#0f172a"
    lineColor: "#64748b"
    clusterBkg: "#f8fafc"
    clusterBorder: "#94a3b8"
    edgeLabelBackground: "#ffffff"
  flowchart:
    minNodeWidth: 80
    curve: basis
    nodeSpacing: 8
    rankSpacing: 40
    padding: 10
---
flowchart TB
  accTitle: Data model and flow
  accDescr: Hevy workouts arrive by event cursor, Strava activities by start time and Obsidian logs by file. Workouts and sets are stored once by natural key. Exercise names are mapped through a file reviewed by a person. Views hold the metric rules and are the only part of the database that the chat and the dashboard can read. A separate check recounts the weekly volume in Python and compares it with the view.
  hevy["<b>Hevy</b><br/>event cursor"]:::ext
  obs["<b>Obsidian logs</b><br/>fill gaps, never<br/>overwrite Hevy"]:::ext
  strava["<b>Strava</b><br/>skips strength,<br/>stores no maps"]:::ext
  alias["<b>Reviewed names</b><br/>one CSV file"]:::sec

  subgraph db["Postgres"]
    w[("<b>workouts</b><br/>key: hevy_id")]:::store
    s[("<b>sets</b><br/>key: workout,<br/>order, index")]:::store
    e[("<b>exercises</b><br/>canonical name,<br/>muscles")]:::store
    c[("<b>cardio_sessions</b><br/>key: strava_id")]:::store
    v["<b>SQL views</b><br/>sets, volume, progression,<br/>cardio, freshness"]:::core
  end
  ver["<b>treino verify</b><br/>recounts sets<br/>in Python"]:::core
  out["<b>Chat and dashboard</b><br/>read views,<br/>never tables"]:::ext

  hevy == "upsert,<br/>soft delete" ==> w
  obs --> w
  alias --> e
  strava == "upsert" ==> c
  w --- s
  s --- e
  s ==> v
  c ==> v
  v -- "compared" --- ver
  v ==> out

  classDef ext fill:#e2e8f0,stroke:#475569,stroke-width:1.5px,color:#0f172a
  classDef core fill:#f0fdfa,stroke:#0f766e,stroke-width:1.5px,color:#134e4a
  classDef sec fill:#fff1f2,stroke:#be123c,stroke-width:1.5px,color:#4c0519
  classDef store fill:#eef2ff,stroke:#4338ca,stroke-width:1.5px,color:#1e1b4b
  style db fill:#fffbeb,stroke:#b45309,stroke-width:1.5px,stroke-dasharray:6 4,color:#78350f
```

</div>

Left out: the map of Hevy exercise templates, the sync cursors and the tables that are still little used (body measurements, daily check-ins and training blocks).

1. **Hevy.** `dump.py` saves the full history to `data/raw/*.json`. `import_hevy.py` loads it in one transaction. Afterwards, `sync.py` reads `/v1/workouts/events` from the cursor in `sync_state` (`hevy_events_since`), applies `updated` events as upserts and `deleted` events as soft deletes (`deleted_at`), oldest first. Then, only if a used exercise with a Hevy template has no primary muscle, it reads the Hevy catalogue and fills what is empty; a catalogue failure is a warning, and the next sync tries again ([ADR 0002](docs/adr/0002-idempotent-incremental-sync.md)).
2. **Strava.** `sync_strava.py` pages activities from 30 days before the last stored start time, so a late upload still enters ([ADR 0002](docs/adr/0002-idempotent-incremental-sync.md)), skips strength sessions, because Hevy is their source, stores only summary fields (no maps, coordinates or location) and advances `strava_last_start` only after all pages succeed. An activity that cannot be read or saved is skipped, and the others enter. If it was already stored, the sync only warns; if not, it exits with code 1 and the cursor waits for it.
3. **Obsidian.** `import_obsidian.py` parses the markdown log tables. On a date that already has a Hevy workout it only fills missing RIR and notes on matching sets; otherwise it creates an `obsidian` workout with a deterministic id.
4. **Catalogue.** `apply_aliases.py` applies the reviewed CSV and merges exercises that share a canonical name, re-pointing their sets.
5. **Analytics.** Views compute effective sets (everything except warm-ups), tonnage, average RPE, weekly volume per muscle (primary 1, each distinct secondary 0.5), best set by Epley e1RM and weekly cardio. Soft-deleted workouts are excluded.
6. **Report.** `report.py` reads `v_session_summary`, `v_exercise_progression` and `v_weekly_cardio` (plus a few direct queries on the tables), `load_steps.py` aggregates `sets` directly, and both write markdown to `reports/`.
7. **Chat.** An AI chat reads the views and the methodology notes through `treino mcp`; both are read-only for it. Its only writes are its own agent folder and Hevy routines, over HTTP and after the owner's yes (see [what the chat may write](#what-the-chat-may-write)). The former coach bot that wrote reviews to an inbox is discontinued.

## Idempotency and deduplication

- **Natural keys everywhere.** `workouts.hevy_id`, `cardio_sessions.strava_id`, `sets(workout_id, exercise_order, set_index)`, `exercise_hevy_templates.template_id`, `body_metrics.date`. Imported records are written with `INSERT ... ON CONFLICT DO UPDATE`.
- **Deterministic ids for log sessions.** Obsidian sessions use `uuid5("obsidian:<date>:<title>")`, so re-importing hits the same row.
- **Removed positions are pruned.** After an upsert, set positions that no longer exist in the source are deleted; unchanged sets keep their ids.
- **Cross-source merge, not copy.** A log row for a day that Hevy already has never creates a second workout; it only enriches the Hevy sets, and never overwrites Hevy loads or reps.
- **Strength sessions in Strava are skipped**, by activity type or by the text Hevy adds to its copies, so one never counts twice as cardio. This also skips a strength session that exists only in Strava.
- **Cursors move last.** The Hevy cursor is the timestamp taken before downloading events, written in the same transaction as the changes; the Strava cursor moves only after all pages are processed, never goes back, and is held by a new activity that failed. A crash means re-reading, never skipping.

## Verification

`verify.py` is the check that the analytics can be trusted:

- for sample workouts, effective sets and tonnage from `v_session_summary` must equal the values recomputed from the raw JSON backup;
- the whole `v_weekly_volume_by_muscle` must equal an independent aggregation of all sets in Python (week start, primary 1, distinct secondary 0.5);
- it prints how many sets have no primary muscle, because the volume per muscle leaves them out without an error;
- table counts are printed so two databases can be compared side by side.

When the data moved between databases, per-table counts were compared and all matched.

The unit tests (`tests/test_*.py`) cover the scheduled job, the history cut-off, load-step rendering, the Strava client, the fictional examples, the CLI and the root wrappers, with no network and no database. `tests/test_database.py` runs the fictional quick start against a throwaway Postgres database, checks the `treino_mcp` role privileges, runs both syncs and the report with the `treino_sync` role against a fake Hevy and a fake Strava, and calls every MCP tool over stdio; CI runs it on every pull request and every push to `main`, with a Postgres service container. `tests/test_mcp_*.py` cover which vault notes are served (hidden folders, symlinks, roles) with the fictional notes in `examples/notes/`, the selected columns and the in-memory server.

## Scheduled job and monitoring

`job.py sync` runs `sync.py` then `sync_strava.py`; `job.py relatorio` runs `report.py --weeks 8` then `load_steps.py`; `job.py painel` runs `treino painel --exigir-fresco` (ADR 0015), which writes the dashboard page atomically and exits 3 when the last Hevy sync is more than two days old. Each job pings `<url>/start`, then `<url>` on success or `<url>/fail` with only the step name and exit code. The URL comes from the environment and is never printed; a failed ping never fails the job; a failed step stops the job with its exit code. A missed or failed run is therefore visible from outside, through the health-check service.

**Database role** ([ADR 0017](docs/adr/0017-limited-role-for-the-syncs.md), accepted, in production since 2026-12-26). `sync` and `relatorio` connect with `DATABASE_URL`, which can be the URL of `treino_sync` (migration `20261226120000_sync_role.sql`). It reads and writes only the six tables of the syncs and reads the three views of the report. It cannot change `canonical_name`, deletes only sets, and has no access to `body_metrics`. `treino setup sync-role` sets its password from `TREINO_SYNC_PASSWORD` and sends it already as a SCRAM verifier. With that URL in place, migrations, the first load, imports, `treino aliases apply`, `treino verify` and the `treino setup *-role` commands use the admin URL, only for that run. The role can still delete every set and mark workouts as removed, so the backup stays the protection against data loss.

## MCP server

`treino mcp` ([ADR 0006](docs/adr/0006-read-only-mcp-server.md), without a persona per [ADR 0007](docs/adr/0007-no-coach-prompt.md)) uses the official MCP Python SDK. In deployment it runs as `treino mcp --http` on an internal port behind the MCP gateway (below), which adds OAuth and the `training_` prefix to tool names; the owner's chat and the live eval ([ADR 0008](docs/adr/0008-live-eval-against-production.md), amendment 1) both go through it. Without `--http` it speaks stdio and opens no port, for a local client; a self-hoster may launch it over SSH, but that is not the deployment.

- **Data.** `mcp_data.py` connects with `TREINO_MCP_DATABASE_URL`, the URL of the `treino_mcp` role, never the admin `DATABASE_URL`. The migration `20261205090000_mcp_readonly_role.sql` creates the role with column-level `SELECT` on the columns each tool reads (never `title` or other free text), `default_transaction_read_only`, a statement timeout, and no `CREATE`/`TEMP`/`EXECUTE` that would let it write even after turning read-only off; the views run with their owner's rights, so the role has no access to the tables. `treino setup mcp-role` sets its password from `TREINO_MCP_PASSWORD`. Each tool selects that fixed list of columns: numbers, dates, canonical exercise names and states. The connection is also opened read-only on the client side.
- **Context, not a persona.** Tool descriptions and results state the view, units, source and `data_through` (the most recent date in the view). There is no MCP prompt.
- **Notes.** `mcp_notes.py` serves every `.md` file under `TREINO_NOTES_DIR`, the root of the training vault, as `notes://methodology/<path>` resources ([ADR 0011](docs/adr/0011-serve-the-whole-training-vault.md)). It skips hidden folders and files (any part starting with a dot), non-Markdown files, symlinks whose resolved path leaves the root or lands in a hidden folder, symlinked folders and files over 1 MiB. `read_raw` re-checks the resolved path. Notes under archive or inbox folders, or in the agent folder (exact name at the root, ADR 0013), never get the restrictions or current-cycle role; notes under a logs folder can only be the current cycle. The whole text of a note is served, with each routine id replaced by `[hidden id]` (`mcp_ids.py`). Each note starts with its last update time and its short version (the `base_version` of a write).
- **Cycle state.** `mcp_cycle.py` parses the flat block of the current-cycle note, computes the next routine and the mesocycle week from `v_session_routine` (migration `20261208120000`) with São Paulo dates ([ADR 0010](docs/adr/0010-computed-cycle-state.md)). The state has only routine letters, and an invalid block is explained with known key names or a line number, never with an id.
- **No health profile.** There is no tool for it.
- **Internal HTTP for the gateway** ([ADR 0012](docs/adr/0012-internal-http-with-gateway-assertion.md)). `treino mcp --http` serves stateless Streamable HTTP with JSON responses on an internal port, with the SDK's DNS rebinding protection on and `allowed_hosts` from the environment. It refuses to start without the gateway HMAC key. `mcp_identity.py` (stdlib only) checks the `X-Gateway-Assertion` header on every request (signature in constant time, `aud` training, short validity, the called method and name, `jti` replay, `training:read`) and answers 401 or 403 with a fixed code. It never trusts the internal network.
- **Errors and logs.** Tool errors are fixed messages (missing configuration, invalid date, query failed with the exception type). No URL, note name or content is logged. The line for a routine save has the routine id and the proposal hash, never a title, an exercise or a load.

## Sending one routine

This is the update of an existing routine. Creating one follows the same preview and hash, but only in one routine folder that the owner made by hand.

<div class="diagram not-content" data-pagefind-ignore tabindex="0" role="region" aria-label="Routine update sequence diagram">

```mermaid
---
config:
  sequence:
    diagramMarginX: 10
    width: 110
    actorMargin: 15
---
sequenceDiagram
  accTitle: Sending one routine to Hevy
  accDescr: The chat asks for a preview, which reads the routine and returns the full text and a hash. The owner reads the text and says yes in the chat. The save must carry the same proposal. A changed proposal is refused before any request to Hevy. If Hevy already has the routine nothing is sent, and if the routine changed since the preview the save is refused. Otherwise it is read once more, the old routine is saved as a snapshot, one PUT goes out, and a read confirms the result.
  autonumber
  participant O as Owner
  participant C as Chat app
  participant T as training-tracker
  participant H as Hevy

  O->>C: asks for<br/>a change
  C->>T: preview:<br/>routine, version
  T->>H: reads the<br/>routine
  H-->>T: routine
  T-->>C: full text,<br/>proposal hash
  C-->>O: shows the<br/>whole text
  O->>C: yes
  C->>T: save: same routine,<br/>version, hash
  alt the proposal is not the one previewed
    T-->>C: proposal_changed,<br/>nothing sent to Hevy
  else same proposal
    T->>H: reads it<br/>again
    H-->>T: routine
    alt Hevy already has it
      T-->>C: already_applied
    else changed since the preview
      T-->>C: stale_version
    else unchanged
      T->>H: reads it once more
      H-->>T: routine
      Note over T: saves a snapshot<br/>of the old routine
      T->>H: one PUT,<br/>never retried
      T->>H: reads it back
      H-->>T: routine
      T-->>C: updated, mismatch<br/>or indeterminate
    end
  end
  Note over O,H: mcp-gateway sits between the chat and training-tracker,<br/>left out here. The server checks the hash,<br/>but it cannot prove that the owner said yes
```

</div>

1. The preview returns the whole routine as text, with the changes marked, and a hash of the proposal. Nothing is stored between the preview and the save.
2. The save builds the hash again from what it received. If it differs, the answer is `proposal_changed` before any request to Hevy.
3. The save compares the routine in Hevy with the proposal first. That makes a retry safe: if the first attempt worked, the answer is `already_applied`.
4. The old routine is saved as a snapshot before the `PUT`. Hevy's API has no delete, so the snapshot is the way back.
5. The `PUT` is never retried. A read afterwards confirms the result, or the answer says that it is not known.

## What the chat may write

Both write paths exist only on the HTTP transport, and each needs its own scope from the gateway.

| Write | Scope | Limits | What is kept |
|---|---|---|---|
| Notes in the agent folder ([ADR 0013](docs/adr/0013-agent-writes-notes-in-its-own-folder.md)) | `training:write` | two tools, for the living plan and the records only; Linux only, with one server process; no link is followed on the way to the file | the previous version of a replaced note, in a hidden history |
| One Hevy routine per call ([ADR 0014](docs/adr/0014-agent-sends-approved-routines-to-hevy.md)) | `training:hevy:write` | the client can call only six Hevy routes and never touches a workout; only the shape of a routine is checked, never a training rule | a snapshot of the old routine before every update |

The owner's yes is required by the instructions given to the chat. The server checks that the routine is the one previewed, but it cannot prove that the yes was given.

A note in the agent folder never becomes a restriction or the current cycle, whatever its name.

## Guardrails expected of a chat

There is no coach persona ([ADR 0007](docs/adr/0007-no-coach-prompt.md)). The guardrails that `agents/coach.md` fixed are now expected of any chat that reads the data, and the eval in [next-steps](docs/next-steps.md#after-the-mvp-in-order) checks them:

- **No diagnosis.** It does not give medical or nutritional advice; anything outside training is referred to a professional.
- **Cites its sources.** Every rule comes from a named methodology note and every number from a tool result, with the view it came from; contradictions between sources are stated, not resolved silently.
- **No rule changes without confirmation.** It may propose a change with the reason; the current rule stays in force until the person confirms.
- **Reads, with two exceptions.** Notes, reports and the database are read-only for the chat, apart from the two writes above.

## Deployment

<div class="diagram not-content" data-pagefind-ignore tabindex="0" role="region" aria-label="Deployment diagram">

```mermaid
---
config:
  theme: base
  fontFamily: "Segoe UI, Arial, sans-serif"
  themeVariables:
    fontFamily: "Segoe UI, Arial, sans-serif"
    fontSize: "15px"
    primaryColor: "#f1f5f9"
    primaryBorderColor: "#334155"
    primaryTextColor: "#0f172a"
    lineColor: "#64748b"
    clusterBkg: "#f8fafc"
    clusterBorder: "#94a3b8"
    edgeLabelBackground: "#ffffff"
  flowchart:
    minNodeWidth: 80
    curve: basis
    nodeSpacing: 4
    rankSpacing: 40
    padding: 8
---
flowchart TB
  accTitle: Deployment
  accDescr: On one server, the MCP service has no published port and is called only by mcp-gateway on an internal network. A scheduled job syncs and then writes the dashboard page, which is served only on a private network. The training notes are mounted read-only. The agent folder and the routine snapshots are the only data folders on the server that the MCP service can write. The owner's computer sends the notes and pulls the agent folder back, one way each.
  chat["<b>Chat app</b>"]:::ext
  dev["<b>Owner's devices</b><br/>private network"]:::ext
  pc["<b>Owner's computer</b><br/>training notes"]:::ext

  subgraph host["One server"]
    gw["<b>mcp-gateway</b><br/>public entry"]:::sec
    mcp["<b>MCP service</b><br/>no published<br/>port"]:::core
    job["<b>Scheduled<br/>job</b><br/>sync, then<br/>dashboard"]:::core
    page["<b>Dashboard</b><br/>static file"]:::core
    pg[("<b>Postgres</b>")]:::store
    vault[("<b>Notes</b><br/>mounted<br/>read-only")]:::store
    agent[("<b>Agent<br/>folder,<br/>snapshots</b><br/>writable")]:::store
  end

  chat == "HTTPS +<br/>OAuth" ==> gw
  gw == "internal<br/>network,<br/>assertion" ==> mcp
  dev -- "HTTPS,<br/>never<br/>public" --> page
  job --> page
  job == "read,<br/>write" ==> pg
  mcp == "views<br/>only" ==> pg
  mcp --> vault
  mcp --> agent
  pc -- "sends<br/>notes" --> vault
  agent -. "pulled back,<br/>one way" .-> pc

  classDef ext fill:#e2e8f0,stroke:#475569,stroke-width:1.5px,color:#0f172a
  classDef core fill:#f0fdfa,stroke:#0f766e,stroke-width:1.5px,color:#134e4a
  classDef sec fill:#fff1f2,stroke:#be123c,stroke-width:1.5px,color:#4c0519
  classDef store fill:#eef2ff,stroke:#4338ca,stroke-width:1.5px,color:#1e1b4b
  style host fill:#fffbeb,stroke:#b45309,stroke-width:1.5px,stroke-dasharray:6 4,color:#78350f
```

</div>

- **No published port.** The MCP service is on an internal network, and only the gateway calls it. Being on that network is not enough: every request needs the gateway's signed assertion.
- **Two writable folders.** The agent folder and the routine snapshots are the only data folders on the server that the MCP service can write. An approved routine goes to Hevy, outside the server.
- **One way each.** The owner's computer sends the notes to the server and pulls the agent folder back. Each file has one place where it is edited.
- **Dashboard.** It is a static file, served only on a private network. It is written after the sync, and only if the sync ends without an error.
