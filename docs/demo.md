---
description: "Site page: run the project with fictional data, with the real output of each command."
---

# Demo

Every command below runs on your machine, with the [fictional data](../examples/README.md) of this repository. The outputs are real, copied from one run on 26 December 2026 with a new database. It needs no account and no API key.

The commands print their messages in Portuguese. Each step says what to look for.

## Set up

You need Python 3.12+, Docker and a POSIX shell. On Windows, use Git Bash and activate the environment with `source .venv/Scripts/activate`.

```sh
git clone https://github.com/adayanecoutinho/training-tracker
cd training-tracker
python -m venv .venv
source .venv/bin/activate   # Git Bash on Windows: source .venv/Scripts/activate
pip install -e .
```

Start a throwaway Postgres and wait until it answers. If port 5432 is in use, read the note after this block first.

```sh
docker run -d --name treino-demo -e POSTGRES_PASSWORD=postgres -p 5432:5432 postgres:17
until docker exec treino-demo pg_isready -h 127.0.0.1 -U postgres; do sleep 1; done
export DATABASE_URL=postgresql://postgres:postgres@127.0.0.1:5432/postgres
treino init-db
```

`treino init-db` prints one line for each migration it applies.

If port 5432 is in use, choose a free one before you start the container, or the commands may reach the other Postgres. If `docker run` already failed because of the port, it left a stopped container: remove it with `docker rm -f -v treino-demo`. Change the first number of `-p` and the port in `DATABASE_URL`. The dashboard step has the other address to change. With 5433, these lines become:

```sh
docker run -d --name treino-demo -e POSTGRES_PASSWORD=postgres -p 5433:5432 postgres:17
export DATABASE_URL=postgresql://postgres:postgres@127.0.0.1:5433/postgres
```

## Load two sources into one database

```sh
mkdir -p data/raw && cp examples/hevy/* data/raw/
treino import-hevy
treino aliases apply
treino import-obsidian
```

```text
Backup importado: 6 templates, 4 treinos, 0 medições
Mapeamentos aplicados: 12; exercícios unidos: 0
Sem mapeamento (0):
Obsidian: 2 sessões independentes, 1 mescladas, 5 séries com RIR, 0 séries sem correspondência, 0 pendentes
```

Four workouts came from the Hevy backup. The handwritten logs added two sessions of their own and one rest day that had cardio. One more log session (`1 mescladas`) was on a day Hevy already had, so it filled in missing details and did not create a second workout.

`treino aliases apply` reads `exercise_aliases.csv`, which has only the fictional names of these examples. Its rows tell the import which log exercise matches which Hevy exercise. If your checkout has a `.env` with real data, this command and the import stop until you run `export EXERCISE_ALIASES_FILE=exercise_aliases.csv OBSIDIAN_LOGS_DIR=examples/obsidian` in the same terminal, from the root of the checkout.

## Check the numbers

```sh
treino verify
```

```text
Conferido treino 1 de 2 (demo-000): 9 séries, 2202.5 kg
Conferido treino 2 de 2 (demo-000): 6 séries, 4662.5 kg
Volume semanal conferido: 43 séries, 26 combinações semana/músculo, iguais às da view
Contagens: {'exercises': 8, 'workouts': 7, 'sets': 45, 'body_metrics': 0}
```

- The first two lines compare two workouts in the view with the backup file. They are different workouts: the command cuts each id to eight characters, so it also numbers them.
- The third line is the recount. Python adds up 43 sets one by one, and the 26 week and muscle totals equal the ones in the SQL view.
- The last line counts the rows: 7 workouts, 45 sets and 8 exercises.

## Run the import again

```sh
treino import-hevy
treino verify
```

```text
Backup importado: 6 templates, 4 treinos, 0 medições
Conferido treino 1 de 2 (demo-000): 9 séries, 2202.5 kg
Conferido treino 2 de 2 (demo-000): 6 séries, 4662.5 kg
Volume semanal conferido: 43 séries, 26 combinações semana/músculo, iguais às da view
Contagens: {'exercises': 8, 'workouts': 7, 'sets': 45, 'body_metrics': 0}
```

The counts are the same. Nothing was added twice.

## Open the dashboard

The dashboard reads the views with its own database role, which cannot read any table. The fictional data is from March and April, so `--hoje` sets the day the page treats as today.

If you chose another port in [Set up](#set-up), first change `5432` in `TREINO_PAINEL_DATABASE_URL` to that port, for example `@127.0.0.1:5433/postgres`.

```sh
export TREINO_PAINEL_PASSWORD="$(python -c 'import secrets; print(secrets.token_urlsafe(24))')"
treino setup painel-role
export TREINO_PAINEL_DATABASE_URL="postgresql://treino_painel:${TREINO_PAINEL_PASSWORD}@127.0.0.1:5432/postgres"
treino painel --hoje 2026-04-17
```

```text
Senha do papel treino_painel definida.
Painel gerado: 98 linhas lidas.
aviso: metas por músculo not_configured; a grade sai só com as séries.
aviso: proposta do plano vivo not_configured; a página diz que não há proposta registrada.
aviso: o último sync do Hevy tem mais de dois dias (ou não existe).
```

The warnings are expected: the demonstration has no weekly targets, no plan and no sync with Hevy. Open `data/painel/index.html` in a browser. Two of its sections:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/dashboard-progression-dark.png">
  <img src="assets/dashboard-progression-light.png" width="592" alt="Dashboard section with four fictional exercises. Each one has the number of sessions, the heaviest load, a small line chart, the latest estimated one-rep maximum and its change since the first session, from 8 to 18 percent up.">
</picture>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/dashboard-weekly-volume-dark.png">
  <img src="assets/dashboard-weekly-volume-light.png" width="592" alt="Dashboard grid of weekly sets per muscle for nine muscles. Only the weeks with fictional workouts have values, and the current week is marked as partial.">
</picture>

Fictional data. The dashboard interface is in Portuguese.

## Send a routine, against a fake Hevy

The chat can send a routine to Hevy only in two steps: a preview, then a save with the same content. These tests run the real code against [a fake Hevy](../tests/fakes/fake_hevy.py) on your machine.

```sh
pip install -e ".[mcp,eval]"
pytest tests/test_mcp_hevy.py -k "proposal_changed or snapshots_then_puts or already_applied" -v
```

```text
tests/test_mcp_hevy.py::UpdateTests::test_already_applied_comes_before_stale_version PASSED [ 14%]
tests/test_mcp_hevy.py::UpdateTests::test_proposal_changed_sends_nothing PASSED [ 28%]
tests/test_mcp_hevy.py::UpdateTests::test_timeout_after_the_put_is_indeterminate_then_already_applied PASSED [ 42%]
tests/test_mcp_hevy.py::UpdateTests::test_unchanged_round_trip_of_edge_values_is_already_applied PASSED [ 57%]
tests/test_mcp_hevy.py::UpdateTests::test_update_snapshots_then_puts_and_verifies PASSED [ 71%]
tests/test_mcp_hevy.py::CreateTests::test_timeout_after_the_post_is_indeterminate_then_already_applied PASSED [ 85%]
tests/test_mcp_hevy.py::CreateTests::test_title_exists_and_already_applied PASSED [100%]

======================= 7 passed, 47 deselected in 6.29s =======================
```

What the main ones check:

| Step | What the test expects |
|---|---|
| Preview a routine with a longer rest | the whole text, with the changed line marked, and a hash |
| Change the rest again after the preview, then save | `proposal_changed`: no write to Hevy and no copy saved |
| Save the previewed routine | `updated`: one copy of the old routine, then one `PUT` |
| Save the same routine again | `already_applied`: no second `PUT` |

The other write is a note in the chat's own folder. It needs Linux and a signed identity, so it is not a step here. Its tests are in [test_mcp_agent_notes.py](../tests/test_mcp_agent_notes.py).

## What this does not show

- The real Hevy and Strava services. Strava needs an account, so the demonstration has no Strava cardio.
- The login. It belongs to [mcp-gateway](https://github.com/adayanecoutinho/mcp-gateway).
- A conversation with a model.

## Clean up

```sh
docker rm -f -v treino-demo
```
