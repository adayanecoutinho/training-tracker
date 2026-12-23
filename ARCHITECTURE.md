# Architecture

## Components

The code is the `treino_evolucao` package in `src/treino_evolucao/`; the module names below are files in that package. `cli.py` is the single entry point (`treino <subcommand>`), and the scripts with the same names at the repository root are thin wrappers kept during the transition.

| Component | Files | Role |
|---|---|---|
| Entry point | `cli.py`, `pyproject.toml` | `treino` command: one subcommand per job, shared argument parsing, error output and exit codes (0 ok, 1 failure, 2 usage). |
| Source clients | `hevy.py`, `strava_client.py`, `strava_auth.py`, `obsidian_parser.py` | Read-only access to the Hevy API, the Strava API (OAuth on loopback, auto refresh, rate-limit aware) and the Obsidian markdown logs. |
| Configuration | `env.py`, `db.py`, `history_config.py` | Load `.env` with the stdlib; connect to Postgres through `DATABASE_URL`; define the start of comparable history (`TRAINING_HISTORY_START`). |
| Importers | `dump.py`, `import_hevy.py`, `sync.py`, `sync_strava.py`, `import_obsidian.py` | Full backup, incremental sync and log import, all idempotent. |
| Exercise catalogue | `canonical_aliases.py`, `generate_aliases.py`, `exercise_aliases.csv`, `apply_aliases.py` | Map every source name to one canonical exercise after human review. |
| Storage and analytics | `supabase/migrations/*.sql`, `init_db.py` | Tables plus the views `v_session_summary`, `v_weekly_volume_by_muscle`, `v_exercise_progression`, `v_weekly_cardio`, and the daily views of ADR 0015 (`v_daily_volume_by_muscle`, which holds the muscle weighting rule and is summed by the weekly view, `v_daily_exercise_volume`, `v_daily_cardio_by_sport`). |
| Verification | `verify.py` | Recompute view results independently and compare. |
| Reports | `report.py`, `load_steps.py` | Descriptive weekly report and observed load steps per exercise. No recommendations. |
| Dashboard | `painel.py`, `painel_role.py` | `treino painel`: one static HTML page with inline SVG and CSS and no JavaScript, written atomically. It reads views with its own read-only role, `treino_painel`, and three notes: the current cycle, the weekly volume targets and the agent's living plan ([ADR 0015](docs/adr/0015-painel-de-evolucao.md)). |
| Scheduling | `job.py`, `Dockerfile` | Run the `sync`, `painel` and `relatorio` jobs and ping an external health check. |
| MCP server | `mcp_server.py`, `mcp_data.py`, `mcp_notes.py`, `mcp_cycle.py`, `mcp_role.py` | `treino mcp`: MCP server, read-only over stdio; the write tools below exist only on `--http`. Tools over the SQL views and a computed cycle state (ADR 0010), through the `treino_mcp` role; every Markdown note of the training vault as a resource (ADR 0011). No prompt, no persona, and no port over stdio. |
| Internal HTTP | `mcp_server.py`, `mcp_identity.py` | `treino mcp --http`: the same server over stateless Streamable HTTP on an internal port, for the gateway only; every request needs the gateway's signed assertion (ADR 0012). |
| Agent notes | `mcp_agent_notes.py` | Only on `--http` and only with `training:write`: the agent writes its living plan and records in the agent folder, mounted on the server and pulled one way to the owner's machine (ADR 0013). |
| Hevy routines | `mcp_hevy.py` | Only on `--http`, only with `TREINO_HEVY_WRITE_KEY` and only with the `training:hevy:*` scopes: list, read, preview and send one routine the owner approved in the chat, through a client limited to six Hevy routes, with a snapshot before every update (ADR 0014). |
| Coach (history) | `agents/coach.md` | Former prompt of an external coach bot. Not used: a chat gets context, not a persona ([ADR 0007](docs/adr/0007-no-coach-prompt.md)). |

## Data flow

1. **Hevy.** `dump.py` saves the full history to `data/raw/*.json`. `import_hevy.py` loads it in one transaction. Afterwards, `sync.py` reads `/v1/workouts/events` from the cursor in `sync_state` (`hevy_events_since`), applies `updated` events as upserts and `deleted` events as soft deletes (`deleted_at`), oldest first.
2. **Strava.** `sync_strava.py` pages activities from the last stored start time (one second of overlap), skips strength sessions, because Hevy is their source, stores only summary fields (no maps, coordinates or location) and advances `strava_last_start` only after all pages succeed.
3. **Obsidian.** `import_obsidian.py` parses the markdown log tables. On a date that already has a Hevy workout it only fills missing RIR and notes on matching sets; otherwise it creates an `obsidian` workout with a deterministic id.
4. **Catalogue.** `apply_aliases.py` applies the reviewed CSV and merges exercises that share a canonical name, re-pointing their sets.
5. **Analytics.** Views compute effective sets (everything except warm-ups), tonnage, average RPE, weekly volume per muscle (primary 1, each distinct secondary 0.5), best set by Epley e1RM and weekly cardio. Soft-deleted workouts are excluded.
6. **Report.** `report.py` reads `v_session_summary`, `v_exercise_progression` and `v_weekly_cardio` (plus a few direct queries on the tables), `load_steps.py` aggregates `sets` directly, and both write markdown to `reports/`.
7. **Chat.** An AI chat reads the views and the methodology notes through `treino mcp`; both are read-only for it. Its only writes are its own agent folder and Hevy routines, over HTTP and after the owner's yes (see [Guardrails](#guardrails-expected-of-a-chat)). The former coach bot that wrote reviews to an inbox is discontinued.

## Idempotency and deduplication

- **Natural keys everywhere.** `workouts.hevy_id`, `cardio_sessions.strava_id`, `sets(workout_id, exercise_order, set_index)`, `exercise_hevy_templates.template_id`, `body_metrics.date`. Imported records are written with `INSERT ... ON CONFLICT DO UPDATE`.
- **Deterministic ids for log sessions.** Obsidian sessions use `uuid5("obsidian:<date>:<title>")`, so re-importing hits the same row.
- **Removed positions are pruned.** After an upsert, set positions that no longer exist in the source are deleted; unchanged sets keep their ids.
- **Cross-source merge, not copy.** A log row for a day that Hevy already has never creates a second workout; it only enriches the Hevy sets, and never overwrites Hevy loads or reps.
- **Strength sessions in Strava are skipped**, by activity type or by the text Hevy adds to its copies, so one never counts twice as cardio. This also skips a strength session that exists only in Strava.
- **Cursors move last.** The Hevy cursor is the timestamp taken before downloading events, written in the same transaction as the changes; the Strava cursor moves only after all pages are processed. A crash means re-reading, never skipping.

## Verification

`verify.py` is the check that the analytics can be trusted:

- for sample workouts, effective sets and tonnage from `v_session_summary` must equal the values recomputed from the raw JSON backup;
- the whole `v_weekly_volume_by_muscle` must equal an independent aggregation of all sets in Python (week start, primary 1, distinct secondary 0.5);
- table counts are printed so two databases can be compared side by side.

When the data moved between databases, per-table counts were compared and all matched.

The unit tests (`tests/test_*.py`) cover the scheduled job, the history cut-off, load-step rendering, the Strava client, the fictional examples, the CLI and the root wrappers, with no network and no database. `tests/test_database.py` runs the fictional quick start against a throwaway Postgres database, checks the `treino_mcp` role privileges and calls every MCP tool over stdio; CI runs it on every push with a Postgres service container. `tests/test_mcp_*.py` cover which vault notes are served (hidden folders, symlinks, roles) with the fictional notes in `examples/notes/`, the selected columns and the in-memory server.

## Scheduled job and monitoring

`job.py sync` runs `sync.py` then `sync_strava.py`; `job.py relatorio` runs `report.py --weeks 8` then `load_steps.py`; `job.py painel` runs `treino painel --exigir-fresco` (ADR 0015), which writes the dashboard page atomically and exits 3 when the last Hevy sync is more than two days old. Each job pings `<url>/start`, then `<url>` on success or `<url>/fail` with only the step name and exit code. The URL comes from the environment and is never printed; a failed ping never fails the job; a failed step stops the job with its exit code. A missed or failed run is therefore visible from outside, through the health-check service.

## MCP server

`treino mcp` ([ADR 0006](docs/adr/0006-read-only-mcp-server.md), without a persona per [ADR 0007](docs/adr/0007-no-coach-prompt.md)) uses the official MCP Python SDK. In deployment it runs as `treino mcp --http` on an internal port behind the MCP gateway (below), which adds OAuth and the `training_` prefix to tool names; the owner's chat and the live eval ([ADR 0008](docs/adr/0008-live-eval-against-production.md), amendment 1) both go through it. Without `--http` it speaks stdio and opens no port, for a local client; a self-hoster may launch it over SSH, but that is not the deployment.

- **Data.** `mcp_data.py` connects with `TREINO_MCP_DATABASE_URL`, the URL of the `treino_mcp` role, never the admin `DATABASE_URL`. The migration `20261205090000_mcp_readonly_role.sql` creates the role with column-level `SELECT` on the columns each tool reads (never `title` or other free text), `default_transaction_read_only`, a statement timeout, and no `CREATE`/`TEMP`/`EXECUTE` that would let it write even after turning read-only off; the views run with their owner's rights, so the role has no access to the tables. `treino setup mcp-role` sets its password from `TREINO_MCP_PASSWORD`. Each tool selects that fixed list of columns: numbers, dates, canonical exercise names and states. The connection is also opened read-only on the client side.
- **Context, not a persona.** Tool descriptions and results state the view, units, source and `data_through` (the most recent date in the view). There is no MCP prompt.
- **Notes.** `mcp_notes.py` serves every `.md` file under `TREINO_NOTES_DIR`, the root of the training vault, as `notes://methodology/<path>` resources ([ADR 0011](docs/adr/0011-serve-the-whole-training-vault.md)). It skips hidden folders and files (any part starting with a dot), non-Markdown files, symlinks whose resolved path leaves the root or lands in a hidden folder, symlinked folders and files over 1 MiB. `read_raw` re-checks the resolved path. Notes under archive or inbox folders, or in the agent folder (exact name at the root, ADR 0013), never get the restrictions or current-cycle role; notes under a logs folder can only be the current cycle. The cycle block is stripped from every served note. Each note starts with its last update time and its short version (the `base_version` of a write).
- **Cycle state.** `mcp_cycle.py` parses the flat block of the current-cycle note, computes the next routine and the mesocycle week from `v_session_routine` (migration `20261208120000`) with São Paulo dates, and strips the block before the note is served ([ADR 0010](docs/adr/0010-computed-cycle-state.md)). Only routine letters leave the server.
- **No health profile.** There is no tool for it.
- **Internal HTTP for the gateway** ([ADR 0012](docs/adr/0012-internal-http-with-gateway-assertion.md)). `treino mcp --http` serves stateless Streamable HTTP with JSON responses on an internal port, with the SDK's DNS rebinding protection on and `allowed_hosts` from the environment. It refuses to start without the gateway HMAC key. `mcp_identity.py` (stdlib only) checks the `X-Gateway-Assertion` header on every request (signature in constant time, `aud` training, short validity, the called method and name, `jti` replay, `training:read`) and answers 401 or 403 with a fixed code. It never trusts the internal network.
- **Errors and logs.** Tool errors are fixed messages (missing configuration, invalid date, query failed with the exception type). No URL, note name or content is logged. The line for a routine save has the routine id and the proposal hash, never a title, an exercise or a load.

## Guardrails expected of a chat

There is no coach persona ([ADR 0007](docs/adr/0007-no-coach-prompt.md)). The guardrails that `agents/coach.md` fixed are now expected of any chat that reads the data, and the eval in [next-steps](docs/next-steps.md#after-the-mvp-in-order) checks them:

- **No diagnosis.** It does not give medical or nutritional advice; anything outside training is referred to a professional.
- **Cites its sources.** Every rule comes from a named methodology note and every number from a tool result, with the view it came from; contradictions between sources are stated, not resolved silently.
- **No rule changes without confirmation.** It may propose a change with the reason; the current rule stays in force until the person confirms.
- **Read-only access.** Methodology notes, reports and the database are read-only for the chat. The only write paths are the agent folder and Hevy routines. Hevy routines (ADR 0014): five tools on the HTTP transport, the save behind `training:hevy:write`, after a preview and the owner's yes to its whole text; no delete exists in the Hevy API, so the current routine is kept as a snapshot before every update. The agent folder (ADR 0013): two tools on the HTTP transport, behind `training:write`, the owner's yes in the conversation and the app's approval; Linux only, with one server process: each path part is opened relative to the already opened agent folder without following links, and a note whose file lives in the agent folder never becomes a restriction or the current cycle, whatever its name or alias.
