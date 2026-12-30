# training-tracker

Strength workouts from **Hevy**, cardio from **Strava** and old handwritten logs from **Obsidian** go into one **Postgres** database. SQL views define each shared metric once, for a private dashboard, a weekly report and an **AI chat**. A sync can run again without adding anything twice, a person reviews exercise names before they are merged, and the chat can write only two things, a routine in Hevy and its own notes, after the owner's yes. That yes is a rule given to the chat: the server cannot prove that it was given.

<picture>
  <source media="(max-width: 640px)" srcset="docs/assets/tt-overview-vertical.svg">
  <img src="docs/assets/tt-overview.svg" width="720" alt="Workouts from the Hevy strength app, cardio from Strava and old handwritten logs go into training-tracker, which is safe to re-run, gives each exercise one name and recounts the weekly volume, then one database gives the same numbers to a private dashboard and to an AI chat, which can write only a routine in Hevy and its own notes, and only after I say yes.">
</picture>

> This is the public version of a personal project. Real training data, notes and infrastructure stay private; everything under `examples/` is fictional.

The site is [adayanecoutinho.github.io/training-tracker](https://adayanecoutinho.github.io/training-tracker/). It is built from these files:

| Page | Open when |
|---|---|
| [Overview](docs/overview.md) | you want the problem, the solution and the status |
| [Demo](docs/demo.md) | you want to see it work on your machine, with fictional data |
| [Architecture](ARCHITECTURE.md) | you want the diagrams, the data flow and what the chat may write |
| [Key decisions](docs/decisions.md) | you want to know why it is built this way, and what it cost |
| [Quality](docs/quality.md) | you want the tests, the known limits and what is not measured |

## Result

- When the data moved between databases, per-table counts were compared and all matched.
- Idempotent sync, monitored scheduled job.

### In production

- The MCP server runs behind the [mcp-gateway](https://github.com/adayanecoutinho/mcp-gateway) with OAuth. The owner uses it from the Claude web app and the phone.
- The chat writes notes in the agent's folder after the owner's explicit yes. It sends a routine to Hevy after a preview of the whole text and an explicit yes.
- A private evolution dashboard is rebuilt after each sync ([ADR 0015](docs/adr/0015-painel-de-evolucao.md)).

### Live eval, 2026-12-21

**11 of 12 scenarios pass**, in one run with 3 repetitions each. The questions went through the same gateway path as the owner's chat, with a read-only client, so the write tools are not covered. Invented values, absent data, unexposed fields and restrictions must pass in all 3 repetitions; tool use, note reading and citation in at least 2 of 3.

- **What failed:** the progression of the most frequent exercise. The chat got the number of workouts wrong.
- **Where the number comes from:** the first scoring of these answers gave 5 of 12. The checkers were then calibrated ([PR 51](https://github.com/adayanecoutinho/training-tracker/pull/51)) and the same stored answers were scored again, with no new run. The difference measures the correction of the checkers, not a better model.
- **What it is not:** a quality rate. It is a single run.

Known limits of the checkers ([details](eval/README.md#diagnose-and-rescore)):

- In data and rule scenarios, some invented dates still pass: a period bound, a list entry, a day written as `DD/MM` without its year or as "6 de janeiro", with or without the year, and a workout date in some wordings, such as "In the workout from DATE you did 40 kg" or a sentence that also denies something ("you did 40 kg, not more"). The usual wordings, such as "On DATE you lifted 40 kg", "In the DATE workout you did 40 kg" and "No treino de DATE você fez 40 kg", fail as they should.
- A workout count written as a word, or tied only to "that week", is not checked against the returned workouts.
- A cause stated as fact without a source passes.
- If the answer names a note it read just to say it did not use it, that still counts as a citation.
- A change followed by the dates of the two weeks fails even when it is right.

## Quick start with the fictional data

Requirements: Python 3.12+ and any Postgres 13+ (local Supabase, or a plain container as below). The [Demo](docs/demo.md) has the same steps with their output, plus the dashboard and a simulated routine.

```bash
python -m venv .venv
source .venv/bin/activate                            # Git Bash on Windows: source .venv/Scripts/activate
pip install -e .                                     # installs the `treino` command

# A throwaway Postgres for the demo (port 5432 in use? See the note below first)
docker run -d --name treino-demo -e POSTGRES_PASSWORD=postgres -p 5432:5432 postgres:17
export DATABASE_URL=postgresql://postgres:postgres@127.0.0.1:5432/postgres

treino init-db                            # apply supabase/migrations/*.sql
mkdir -p data/raw && cp examples/hevy/* data/raw/
treino import-hevy                        # fictional Hevy backup -> Postgres
treino aliases apply                      # canonical exercise names (fictional exercise_aliases.csv)
treino import-obsidian                    # fictional Obsidian logs (examples/obsidian)
treino import-hevy                        # run again: counts do not change
treino verify                             # views vs. independent recount
treino report --all                       # optional: reports/relatorio-YYYY-MM-DD.md
treino load-steps                         # optional: reports/cargas-*.md
```

**If port 5432 is in use**, choose a free one before you start the container, or the commands may reach the other Postgres. If `docker run` already failed because of the port, it left a stopped container: remove it with `docker rm -f -v treino-demo`. Change the first number of `-p` and the port in every address on this page. With 5433:

```bash
docker run -d --name treino-demo -e POSTGRES_PASSWORD=postgres -p 5433:5432 postgres:17
export DATABASE_URL=postgresql://postgres:postgres@127.0.0.1:5433/postgres
```

With a local Supabase instead (`npx --yes supabase start`), migrations are applied automatically and the default `DATABASE_URL` (port 58322) already points to it.

**Exercise names with real data.** The `exercise_aliases.csv` in this repository has only the fictional names of `examples/`. Keep your reviewed file outside the repository and set its full path in `.env` before `treino aliases generate`, `treino aliases apply` or `treino import-obsidian`, for example when you rebuild the database:

```bash
EXERCISE_ALIASES_FILE=/path/outside/the/repo/exercise_aliases.csv
```

Without it, these three commands stop with an error, before they write anything, when `OBSIDIAN_LOGS_DIR` or `HEVY_API_KEY` is set. The scheduled jobs do not read this file.

To run the quick start in a checkout whose `.env` already points to real data, first run this in the same terminal, from the root of the checkout. The quick start also overwrites `data/raw/`; use a separate clone if you keep a Hevy backup there.

```bash
export EXERCISE_ALIASES_FILE=exercise_aliases.csv OBSIDIAN_LOGS_DIR=examples/obsidian
```

With real accounts: copy `.env.example` to `.env`, fill `HEVY_API_KEY` (and `STRAVA_CLIENT_ID` / `STRAVA_CLIENT_SECRET`), then `treino check`, `treino dump`, `treino sync-hevy`, `treino setup strava` once and `treino sync-strava`. Scheduled runs: `treino job sync` and `treino job relatorio`, with `HEALTHCHECK_URL_SYNC` / `HEALTHCHECK_URL_RELATORIO` set. On a server, their `DATABASE_URL` can use the limited `treino_sync` role instead of the admin one: `treino setup sync-role` sets its password ([ADR 0017](docs/adr/0017-limited-role-for-the-syncs.md), accepted, in production since 2026-12-26). The evolution dashboard ([ADR 0015](docs/adr/0015-painel-de-evolucao.md)): `treino painel` writes one self-contained `data/painel/index.html` (inline SVG and CSS, no JavaScript) with the `treino_painel` role from `TREINO_PAINEL_DATABASE_URL`; `treino job painel` runs it after the sync and fails its health check (`HEALTHCHECK_URL_PAINEL`) when the last Hevy sync is more than two days old. Serving it on a private network is in [docs/deploy-painel.md](docs/deploy-painel.md).

### Old script names

The code lives in the `src/treino_evolucao/` package. During the transition the old scripts at the root (`python sync.py`, `python job.py sync`, `python report.py --weeks 8`, ...) are thin wrappers over the same modules and behave exactly as before, so existing schedules keep working without installing the package. `treino --help` lists every subcommand; errors exit with code 1 and a one-line message (`--debug` shows the traceback).

## MCP server

`treino mcp` is an MCP server ([ADR 0006](docs/adr/0006-read-only-mcp-server.md)) built with the official Python SDK. By default it speaks stdio, opens no port and is read-only, for a local client. `treino mcp --http` serves an internal HTTP transport for the MCP gateway only (below); that is the deployed path, and the only one that can have write tools. There is no prompt and no persona ([ADR 0007](docs/adr/0007-no-coach-prompt.md)); any MCP chat gets context:

- **Tools** over the SQL views: `session_summary`, `weekly_volume_by_muscle`, `exercise_progression`, `weekly_cardio`, plus `list_exercises` (with `limit`, like the other tools) and `period_totals`, the totals per exercise, muscle and cardio sport for any window over the daily views ([ADR 0015](docs/adr/0015-painel-de-evolucao.md)). Each description and result says which view it reads, the units, the source and `data_through`, the date of the most recent data. Results carry only numbers, dates, canonical exercise names and states: no workout title, session note or other free text. The `treino_mcp` role has column-level `SELECT` on those same columns only.
- **Cycle state** ([ADR 0010](docs/adr/0010-computed-cycle-state.md)): `cycle_state`, also returned inside `training_constraints`, computes the last and next routine and the mesocycle week from the Hevy `routine_id` of each workout and a flat front matter block in the current-cycle note. It returns routine letters only. The note is served whole, with each routine id replaced by `[hidden id]`.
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

Self-hosting note: a stdio client can also launch `treino mcp` on another host over SSH, with `TREINO_MCP_DATABASE_URL` and `TREINO_NOTES_DIR` in that host's `.env` (never the admin `DATABASE_URL`). This is a generic option of the project, not the deployment and not the live eval.

### Behind the gateway (internal HTTP)

`treino mcp --http` serves the same read tools and notes, plus the agent-note and Hevy routine tools below, over stateless Streamable HTTP at `/mcp`, for the MCP gateway on an internal network only ([ADR 0012](docs/adr/0012-internal-http-with-gateway-assertion.md)). Every request needs the gateway's signed `X-Gateway-Assertion` header; without the key the server does not start. Never publish this port to the internet.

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
export TREINO_EVAL_GATEWAY_URL=https://<gateway>/mcp
export TREINO_EVAL_CLIENT_ID=<client id> TREINO_EVAL_CLIENT_SECRET=<client secret>
export TREINO_EVAL_PRIVATE_SCENARIOS=/path/outside/any/git/checkout/private.json  # required
python -m eval login
python -m eval --live --client claude-code --repetitions 3 --scorecard scorecard.md
```

The live eval runs against the same path as the owner's chat: the MCP gateway over Streamable HTTP, with `training_` tool names, through a confidential OAuth client of its own with `training:read` only ([ADR 0008, amendment 1](docs/adr/0008-live-eval-against-production.md)). `python -m eval login` runs the browser login (PKCE, loopback redirect) and keeps the token in `TREINO_EVAL_OUT`, outside any git checkout; a token with any other scope is refused. The oracle and headless Claude Code use the same URL and token; `mcp.json` is written in `TREINO_EVAL_OUT`. `--repetitions` must be 3. `--client anthropic` still calls the API (`ANTHROPIC_API_KEY`). Live traces never go inside a git checkout. The scorecard is pass or fail only. Optional `TREINO_EVAL_ROLES` is a JSON role map outside any git checkout. Details: [eval/README.md](eval/README.md).

## Tests

```bash
pip install -e ".[mcp,eval]"
pytest tests -q
```

The database tests are skipped unless `TREINO_TEST_DATABASE_URL` points to a Postgres server where the user can create databases. They create a database with a random name and drop it at the end, so no existing database is touched:

```bash
TREINO_TEST_DATABASE_URL=postgresql://postgres:postgres@127.0.0.1:5432/postgres \
  python -m unittest discover -s tests -p "test_database.py" -v
```

Do not use bare `unittest discover` for the full suite: it needs the `[eval]` extra. What the tests cover is in [Quality](docs/quality.md#tests).

## Work on the site

The five pages above are also built as a site with Starlight ([ADR 0016](docs/adr/0016-documentation-site.md)). Edit the Markdown files, not the copies in `site/`. It needs Node.js 24.

```bash
cd site
npm ci
npm run dev
```

`npm run build` checks every internal link. After a change to a number in the Overview or in Quality, run `python scripts/check_overview_numbers.py`.

## Docker image

The `Dockerfile` installs the package with `pip install ".[mcp]"` (not editable) on Python 3.14 and sets `TREINO_ROOT=/app`. That puts `treino` (including `treino mcp`) on PATH while keeping the root wrappers so existing schedules can still run `python job.py sync` and `python job.py relatorio`. There is no `ENTRYPOINT`; the default `CMD` only keeps the container alive for `docker exec` / Scheduled Tasks. Secrets, `data/`, `eval/` and `examples/` stay out of the image via `.dockerignore`.

```bash
docker build -t training-tracker .
docker run --rm --entrypoint treino training-tracker --help
docker run --rm --entrypoint python training-tracker -c "import mcp"
```

## Notes

- Code comments, reports and the historical coach notes (`agents/coach.md`) are in Brazilian Portuguese; the top-level docs are in English.
- Every decision: [docs/adr/](docs/adr/README.md). Current behaviour (pt-BR): [docs/como-funciona.md](docs/como-funciona.md). Next steps: [docs/next-steps.md](docs/next-steps.md).

## License

MIT, see [LICENSE](LICENSE).
