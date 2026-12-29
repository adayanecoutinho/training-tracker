---
description: "Site page: tests, quality scenarios, known limits and what is not measured."
---

# Quality

What is tested, how the numbers are checked, and what is not measured. "In CI" means on every pull request and every push to `main`. The secret scan runs on every push to any branch too.

## Tests

| Check | Result | Source |
|---|---|---|
| Automated tests | 1,204 passed | [CI run](https://github.com/adayanecoutinho/training-tracker/actions/runs/51341701193) on commit `608dc78`, 23 December 2026 |
| Database tests | 4 passed, against a real Postgres 17 | same run, separate job |
| Offline evaluation | 19 stored answers scored, all pass | same run |
| Secret scan, full history | 105 commits scanned, no leaks found | same run |
| Container image | builds, and the command line and the MCP library load | same run |

Five tests are skipped in the first job. Four are the database tests, which run in their own job. The fifth needs a file system that ignores upper and lower case.

The main groups:

| Area | Tests | What they check |
|---|---|---|
| Evaluation of chat answers | 900 | whether a wrong number, date or source in a chat's answer is caught |
| [Dashboard](../tests/test_painel.py) | 69 | what the page shows, stale data, and that it has no script or external address |
| [Hevy routines](../tests/test_mcp_hevy.py) | 54 | preview, save, repeat, revert and every failure, against a fake Hevy |
| [Cycle state](../tests/test_mcp_cycle.py) | 45 | the computed next routine and week |
| [Agent notes](../tests/test_mcp_agent_notes.py) | 45 | what can be written, links that try to leave the folder, versions |
| [Signed identity](../tests/test_mcp_http.py) | 21 | missing, expired, reused and mismatched assertions |

Three out of four tests are for the evaluation code, so the total says little about the rest of the code. Every test uses fictional data.

## Sources and write paths

| Fact | Value | Source |
|---|---|---|
| Sources in one database | 3 | Hevy, Strava and handwritten logs: [the importers](../ARCHITECTURE.md#data-flow) |
| Narrow write paths | 2 | a Hevy routine and the agent's own notes: [what the chat may write](../ARCHITECTURE.md#what-the-chat-may-write) |

## Quality scenarios

All of them have a test in CI.

| Attribute | Stimulus | Response | Measure |
|---|---|---|---|
| Idempotency | The same backup is imported twice | No row is duplicated | same counts, and the view equals the recount: `test_quick_start_is_idempotent_and_verified` |
| Least privilege | The chat's database role tries a table or a free-text column | Postgres refuses | permission denied: [test_database.py](../tests/test_database.py) |
| Safe writes | The proposal sent differs from the one previewed | The save is refused | `proposal_changed`, 0 writes to Hevy: `test_proposal_changed_sends_nothing` |
| Concurrency | The routine in Hevy changed after the preview | The save is refused after a read | `stale_version`, no new write: `test_stale_version` in [test_mcp_hevy.py](../tests/test_mcp_hevy.py) |
| Recoverability | A `PUT` lands but its answer never arrives | The result is `indeterminate`, and asking again finds the routine already there | no second `PUT`: `test_timeout_after_the_put_is_indeterminate_then_already_applied` |
| Access control | An assertion is reused, or was signed for another tool | Refused before the tool runs | 401, `identity.replayed` or `identity.wrong_call`: [test_mcp_http.py](../tests/test_mcp_http.py) |
| Privacy | Marker words go through a routine write and a note write | None reaches the logs | 0 markers: [test_mcp_hevy.py](../tests/test_mcp_hevy.py), [test_mcp_agent_notes.py](../tests/test_mcp_agent_notes.py) |
| Freshness | The last sync is more than two days old | The page shows a warning and the job reports a failure | exit code 3: [test_painel.py](../tests/test_painel.py) |

## Evaluation of chat answers

The [offline evaluation](../eval/README.md) scores 19 stored answers about fictional data, without calling a model. It checks the numbers, the sources and whether a training restriction was respected. It shows that the checkers work. It does not show how a model behaves.

The [live evaluation](../README.md#live-eval-2026-12-21) asks a real chat about the real data. The published result comes from one run, on 21 December 2026, with 3 repetitions of each scenario: 11 of 12 scenarios passed. In the one that failed, about the progression of an exercise, the chat got the number of workouts wrong. The first scoring of the same answers gave 5 of 12. The checkers were then [calibrated](https://github.com/adayanecoutinho/training-tracker/pull/51) and the stored answers were scored again, without a new run, so the difference comes from the checkers and not from a better model. The write tools were not covered. A single run is not a quality rate.

## Security and privacy

- **Database.** The chat and the dashboard each have a role that can read only selected columns of the views. Neither can read a table, write or create anything.
- **Requests.** Every request to the deployed server needs a signed assertion from the gateway, valid for at most 60 seconds plus 30 seconds of clock tolerance ([ADR 0012](adr/0012-internal-http-with-gateway-assertion.md)).
- **Logs.** A write leaves one line with the tool, the result and the caller. A routine write also has the routine id and the proposal hash. No title, exercise, load or note text.
- **Strava.** Only summary fields are stored. No maps, coordinates or location.
- **Model provider.** What a tool answers does reach the provider of the chat.

## Known limits

- **The "yes" is a rule for the model.** The server checks that the routine is the one previewed. It cannot prove that the owner approved it.
- **Details from old logs are matched by position.** When a log and Hevy have the same number of sets for an exercise, notes and effort (reps in reserve) go to the set in the same position, without comparing load or repetitions. If Hevy later changes the exercise in that position, the old effort value stays.
- **A late workout can appear twice.** If a Hevy workout arrives after the log of the same day was imported, both stay until the logs are imported again. The scheduled job does not do that.
- **Merging logs into Hevy has no unit test.** It runs in the end-to-end database test only.
- **A strength session that exists only in Strava is skipped.** Hevy is the source for strength.
- **Dumbbell loads are not normalized.** Some are the total of both hands and some are per hand, so the dashboard leaves dumbbell exercises out of progression.
- **Adding text to a note again can duplicate it.** This can happen when the connection drops after the text was saved.
- **Protection against a reused assertion is in memory.** It works for one process, and a restart clears it.
- **One user and one server, by design.**

## Not measured

- Response time, and behaviour under load.
- Availability as a percentage.
- Test coverage percentage.
- A quality rate for a chat's answers: the published result is a single live run.
- Whether the training itself improves.
