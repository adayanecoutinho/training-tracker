# training-tracker

A small, honest training-data pipeline: strength workouts from **Hevy**, cardio from **Strava** and older hand-written logs from **Obsidian** are merged into **Postgres**, summarized by SQL views into a weekly report, and offered as read-only context to an **AI chat**, without a coach persona.

> This is the public version of a personal project. Real training data, notes and infrastructure stay private; everything under `examples/` is fictional.

## Problem

Training history was scattered: months of workouts in a markdown table, newer ones in the Hevy app, cardio in Strava. None of it could answer simple questions ("did weekly volume per muscle actually go up?", "which loads have I really used on this machine?") and an AI assistant reading raw exports would guess, double count and invent rules.

## Solution

- **One schema, many sources.** Idempotent importers load each source into the same Postgres tables, with a natural key per record so re-running never duplicates anything.
- **Analytics in SQL views.** Session summary, weekly volume per muscle and per-exercise progression (Epley e1RM) live in versioned SQL views that the report reads and `verify.py` checks against an independent recount.
- **Human-reviewed exercise names.** The same movement has different names across apps; a reviewed alias CSV maps them to one canonical name and uncertain matches stay unmapped until a person decides.
- **Descriptive reports, context for any chat.** `report.py` only describes what happened. There is no coach persona ([ADR 0007](docs/adr/0007-no-coach-prompt.md)): a chat gets the numbers and the methodology notes read-only, and is expected to cite them and never change a rule without confirmation. `agents/coach.md` is kept as history.
- **Scheduled and monitored.** `job.py` runs the sync and the weekly report and pings an external health check on start, success and failure.

## Result

- 152 workouts, 3,031 sets, 488 exercises and 101 cardio sessions migrated with matching counts.
- Idempotent sync, monitored scheduled job.

## Architecture

```mermaid
flowchart LR
    H[Hevy API<br/>strength] -->|dump.py / sync.py<br/>event cursor| ETL
    S[Strava API<br/>cardio] -->|sync_strava.py<br/>start-time cursor| ETL
    O[Obsidian logs<br/>read-only] -->|import_obsidian.py<br/>merge, no duplicates| ETL
    ETL[Idempotent ETL<br/>upserts + alias review] --> PG[(Postgres<br/>tables)]
    PG --> V[SQL views<br/>session summary, weekly volume,<br/>progression, weekly cardio]
    V --> CHK[verify.py<br/>independent recount]
    V --> R[report.py / load_steps.py<br/>weekly report]
    R --> C[AI chat<br/>reads the report and the<br/>methodology notes read-only]
    V -->|read-only role| M[treino mcp<br/>MCP server, stdio]
    N[Training vault notes<br/>read-only] --> M
    M -->|SSH, no public port| C
    J[job.py<br/>scheduler] -.runs.-> ETL
    J -.runs.-> R
    J -.ping start/success/fail.-> HC[External health check]
```

Details: [ARCHITECTURE.md](ARCHITECTURE.md) · decisions: [docs/adr/](docs/adr/README.md) · current behaviour (pt-BR): [docs/como-funciona.md](docs/como-funciona.md).

## Quick start with the fictional data

Requirements: Python 3.12+ and any Postgres 13+ (local Supabase, or a plain container as below).

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\Activate.ps1
pip install -e .                                     # installs the `treino` command

# A throwaway Postgres for the demo
docker run -d --name treino-demo -e POSTGRES_PASSWORD=postgres -p 5432:5432 postgres:17
export DATABASE_URL=postgresql://postgres:postgres@127.0.0.1:5432/postgres

treino init-db                            # apply supabase/migrations/*.sql
mkdir -p data/raw && cp examples/hevy/* data/raw/
treino import-hevy                        # fictional Hevy backup -> Postgres
treino aliases apply                      # reviewed canonical exercise names
treino import-obsidian                    # fictional Obsidian logs (examples/obsidian)
treino import-hevy                        # run again: counts do not change
treino verify                             # views vs. independent recount
treino report --all                       # reports/relatorio-YYYY-MM-DD.md
treino load-steps                         # reports/cargas-*.md
```

With a local Supabase instead (`npx --yes supabase start`), migrations are applied automatically and the default `DATABASE_URL` (port 58322) already points to it.

With real accounts: copy `.env.example` to `.env`, fill `HEVY_API_KEY` (and `STRAVA_CLIENT_ID` / `STRAVA_CLIENT_SECRET`), then `treino check`, `treino dump`, `treino sync-hevy`, `treino setup strava` once and `treino sync-strava`. Scheduled runs: `treino job sync` and `treino job relatorio`, with `HEALTHCHECK_URL_SYNC` / `HEALTHCHECK_URL_RELATORIO` set. The evolution dashboard ([ADR 0015](docs/adr/0015-painel-de-evolucao.md)): `treino painel` writes one self-contained `data/painel/index.html` (inline SVG and CSS, no JavaScript) with the `treino_painel` role from `TREINO_PAINEL_DATABASE_URL`; `treino job painel` runs it after the sync and fails its health check (`HEALTHCHECK_URL_PAINEL`) when the last Hevy sync is more than two days old. Serving it on a private network is in [docs/deploy-painel.md](docs/deploy-painel.md).

### Old script names

The code lives in the `src/treino_evolucao/` package. During the transition the old scripts at the root (`python sync.py`, `python job.py sync`, `python report.py --weeks 8`, ...) are thin wrappers over the same modules and behave exactly as before, so existing schedules keep working without installing the package. `treino --help` lists every subcommand; errors exit with code 1 and a one-line message (`--debug` shows the traceback).

## Read-only MCP server

`treino mcp` is an MCP server ([ADR 0006](docs/adr/0006-read-only-mcp-server.md)) built with the official Python SDK. By default it speaks stdio: it opens no port, and a client reaches it by running it over SSH. `treino mcp --http` adds an internal HTTP transport for the gateway only (below). There is no prompt and no persona ([ADR 0007](docs/adr/0007-no-coach-prompt.md)); any MCP chat gets context:

- **Tools** over the four views: `session_summary`, `weekly_volume_by_muscle`, `exercise_progression`, `weekly_cardio`, plus `list_exercises` (with `limit`, like the other tools) and `period_totals`, the totals per exercise, muscle and cardio sport for any window over the daily views ([ADR 0015](docs/adr/0015-painel-de-evolucao.md)). Each description and result says which view it reads, the units, the source and `data_through`, the date of the most recent data. Results carry only numbers, dates, canonical exercise names and states: no workout title, session note or other free text. The `treino_mcp` role has column-level `SELECT` on those same columns only.
- **Cycle state** ([ADR 0010](docs/adr/0010-computed-cycle-state.md)): `cycle_state`, also returned inside `training_constraints`, computes the last and next routine and the mesocycle week from the Hevy `routine_id` of each workout and a flat front matter block in the current-cycle note. It returns routine letters only; the block is removed from the served note.
- **Resources:** every Markdown note under `TREINO_NOTES_DIR`, the root of the training vault ([ADR 0011](docs/adr/0011-serve-the-whole-training-vault.md)): methodology, scientific background, archive, logs and inboxes. Hidden folders (`.obsidian`, `.claude`, any `.*`), non-Markdown files, symlinks that leave the root and files over 1 MiB are not served. Only the restriction and current-cycle notes are embedded in the instructions and returned by `training_constraints`. Each note starts with the time it was last updated and its short version. `training_constraints` also returns the agent's living plan and the precedence order (ADR 0013).
- **No health-profile tool.**

Try it with the fictional data after the quick start:

```bash
pip install -e ".[mcp]"
export TREINO_MCP_PASSWORD='<at least 16 characters>'
treino init-db                            # creates the treino_mcp role (column SELECT on the views only)
treino setup mcp-role                     # sets its password from TREINO_MCP_PASSWORD
export TREINO_MCP_DATABASE_URL="postgresql://treino_mcp:${TREINO_MCP_PASSWORD}@127.0.0.1:5432/postgres"
npx @modelcontextprotocol/inspector treino mcp   # or any MCP client that launches a command
```

### Over an SSH tunnel

On the host that runs the database, keep `TREINO_MCP_DATABASE_URL` and `TREINO_NOTES_DIR` (the vault root) in the project's `.env` (never the admin `DATABASE_URL` for this). On the client, the MCP server command is `ssh`, so stdio travels inside the SSH session and nothing listens on a port:

```json
{
  "mcpServers": {
    "training": {
      "command": "ssh",
      "args": ["-T", "training-host", "/opt/training-tracker/.venv/bin/treino", "mcp"]
    }
  }
}
```

`training-host` and `/opt/training-tracker` are placeholders. To limit the key to this one command, prefix it in the host's `authorized_keys` with `command="/opt/training-tracker/.venv/bin/treino mcp",no-port-forwarding,no-agent-forwarding,no-X11-forwarding,no-pty`.

### Behind the gateway (internal HTTP)

`treino mcp --http` serves the same tools and notes over stateless Streamable HTTP at `/mcp`, for the MCP gateway on an internal network only ([ADR 0012](docs/adr/0012-internal-http-with-gateway-assertion.md)). Every request needs the gateway's signed `X-Gateway-Assertion` header; without the key the server does not start. Never publish this port to the internet.

```bash
export TREINO_GATEWAY_HMAC_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"  # same value in the gateway
export TREINO_MCP_HTTP_HOST=0.0.0.0                 # inside a container; default 127.0.0.1
export TREINO_MCP_HTTP_PORT=8000                    # default 8000
export TREINO_MCP_ALLOWED_HOSTS=treino-mcp:8000     # Host values the gateway sends
treino mcp --http
```

`TREINO_GATEWAY_HMAC_KEY_PREVIOUS` accepts the old key during a rotation. A POST to `/mcp` without the header answers 401, which is enough for a healthcheck.

Only this transport has the two write tools of [ADR 0013](docs/adr/0013-agent-writes-notes-in-its-own-folder.md), `write_agent_note` and `append_agent_note`, only on Linux with one server process, and only for an assertion that carries `training:write`. They write the living plan and records in the agent folder, `<vault root>/Agente` (`TREINO_AGENT_DIR` changes the name), which must be a read-write bind mount; the server never creates it. Deploy steps: [docs/deploy-escrita-do-agente.md](docs/deploy-escrita-do-agente.md).

Only this transport has the five Hevy routine tools of [ADR 0014](docs/adr/0014-agent-sends-approved-routines-to-hevy.md), and only when `TREINO_HEVY_WRITE_KEY` is set: `hevy_list_routines`, `hevy_get_routine`, `hevy_find_exercise_templates` and `hevy_preview_routine` need `training:hevy:read`, and `hevy_save_routine` needs `training:hevy:write`. A save needs the snapshot folder `TREINO_HEVY_SNAPSHOT_DIR` (a read-write bind mount the server never creates); new routines go only into the routine folder named by `TREINO_HEVY_FOLDER` (default `Agente`), which the owner creates in the app. Deploy steps: [docs/deploy-escrita-no-hevy.md](docs/deploy-escrita-no-hevy.md).

## Eval: any chat with the MCP

`eval/` scores a general-purpose chat that only has `treino mcp` tools and methodology resources ([ADR 0007](docs/adr/0007-no-coach-prompt.md), [ADR 0008](docs/adr/0008-live-eval-against-production.md)). Offline, it measures tools and resources (soft gate ≥ 90%), numbers against the fictional fixtures (hard gate) and restriction respect (hard gate). Command and the live path: [eval/README.md](eval/README.md).

### Offline (default, no API key, what CI runs)

```bash
pip install -e ".[mcp,eval]"
pytest tests -q
python -m eval                         # re-scores eval/fixtures/traces/pass_*.json
```

### Live (not run in CI)

```bash
export TREINO_EVAL_ALLOW_LIVE=1
export TREINO_EVAL_OUT=/path/outside/any/git/checkout
export TREINO_EVAL_SERVER_CMD='ssh treino-mcp@host'
python -m eval --live --client claude-code --repetitions 3 --scorecard scorecard.md
```

The runner writes `mcp.json` in `TREINO_EVAL_OUT` from `TREINO_EVAL_SERVER_CMD` (default `treino mcp`). That command must not contain a secret. `--repetitions` must be 3. `--client anthropic` still calls the API (`ANTHROPIC_API_KEY`) against that same command. Live traces never go inside a git checkout. The scorecard is pass or fail only. The file's `env` is the mcp default plus `PROGRAMDATA`, `USERPROFILE`, `HOMEDRIVE`, `HOMEPATH`, `SystemRoot`, `SSH_AUTH_SOCK` and `PATH` when those are set. Optional `TREINO_EVAL_ROLES` is a JSON role map outside any git checkout. Details: [eval/README.md](eval/README.md).

## Tests

```bash
pip install -e ".[mcp,eval]"
pytest tests -q
```

`tests/test_eval_checkers.py` imports the `eval` package and needs the `[eval]` extra (PyYAML, pytest). The other tests need `pip install -e ".[mcp]"`; without that extra the MCP server tests are skipped. CI installs `.[mcp,eval]`, runs `pytest tests`, then offline `python -m eval.runner`, builds the Docker image and smoke-tests `treino` / `python job.py` / `import mcp` (no secrets), plus a [gitleaks](https://github.com/gitleaks/gitleaks) secret scan on every push. Do not use bare `unittest discover` for the full suite: it still imports `test_eval_checkers.py` and fails if `[eval]` is missing.

The database test (`tests/test_database.py`) runs the fictional quick start (migrations, imports twice with unchanged counts, `verify`, reports) through `treino`, then checks that the `treino_mcp` and `treino_painel` roles can read their view columns and nothing else, that the weekly muscle view returns the same rows before and after it became the sum of the daily view, and calls every MCP tool through `treino mcp` over stdio. It runs only when `TREINO_TEST_DATABASE_URL` points to a Postgres server where the user can create databases: it creates a database with a random name, uses it and drops it, so no existing database is touched. CI runs it against a `postgres:17` service container, and then the same steps with the old script names.

```bash
TREINO_TEST_DATABASE_URL=postgresql://postgres:postgres@127.0.0.1:5432/postgres \
  python -m unittest discover -s tests -p "test_database.py" -v
```

## Docker image

The `Dockerfile` installs the package with `pip install ".[mcp]"` (not editable) on Python 3.14 and sets `TREINO_ROOT=/app`. That puts `treino` (including `treino mcp`) on PATH while keeping the root wrappers so existing schedules can still run `python job.py sync` and `python job.py relatorio`. There is no `ENTRYPOINT`; the default `CMD` only keeps the container alive for `docker exec` / Scheduled Tasks. Secrets, `data/`, `eval/` and `examples/` stay out of the image via `.dockerignore`.

```bash
docker build -t training-tracker .
docker run --rm --entrypoint treino training-tracker --help
docker run --rm --entrypoint python training-tracker -c "import mcp"
```

## Notes

- Code comments, reports and the historical coach notes (`agents/coach.md`) are in Brazilian Portuguese; the top-level docs are in English.
- Next steps: [docs/next-steps.md](docs/next-steps.md).

## License

MIT, see [LICENSE](LICENSE).
