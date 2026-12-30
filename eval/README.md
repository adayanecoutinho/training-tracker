---
description: How to score a chat connected to the training MCP, offline or live.
---

# Eval

Offline scoring re-checks fixture traces and does not call a model. Live scoring asks Claude Code, or the Anthropic API, and takes reference numbers from the MCP server ([ADR 0008](../docs/adr/0008-live-eval-against-production.md)).

| File | When to open |
|---|---|
| [scenarios.yaml](scenarios.yaml) | the offline cases and their fixed fictional weeks |
| [scenarios-live.yaml](scenarios-live.yaml) | the twelve production questions, with dates and notes resolved at run time |

## Offline

```bash
pip install -e ".[mcp,eval]"
python -m eval
```

That re-scores `eval/fixtures/traces/pass_*.json`. It is what CI runs.

## Live

Do not point this at a real server from CI. Traces go outside any git checkout. The scorecard is the only file that can be committed.

The live eval reaches the training MCP the same way as the owner's chat: the MCP gateway over Streamable HTTP, with the `training_` tool names and the server instructions the gateway forwards ([ADR 0008, amendment 1](../docs/adr/0008-live-eval-against-production.md)). It has its own confidential OAuth client at the gateway (authorization code with PKCE and a client secret, loopback redirect `http://127.0.0.1:<port>/callback`), with `training:read` only, so it never sees a write tool.

```bash
export TREINO_EVAL_ALLOW_LIVE=1
export TREINO_EVAL_OUT=/path/outside/any/git/checkout
export TREINO_EVAL_GATEWAY_URL=https://<gateway>/mcp
export TREINO_EVAL_OAUTH_METADATA_URL=https://<gateway>/.well-known/oauth-authorization-server  # optional
export TREINO_EVAL_CLIENT_ID=<client id>
export TREINO_EVAL_CLIENT_SECRET=<client secret>
export TREINO_EVAL_PRIVATE_SCENARIOS=/path/outside/any/git/checkout/private.json
python -m eval login            # once; again when the run asks for it
python -m eval --live --client claude-code --repetitions 3 --scorecard scorecard.md
```

| Variable | What it is |
|---|---|
| `TREINO_EVAL_GATEWAY_URL` | the gateway MCP endpoint; https only |
| `TREINO_EVAL_OAUTH_METADATA_URL` | optional authorization server metadata URL; without it, discovery from the gateway URL (RFC 9728, then RFC 8414) |
| `TREINO_EVAL_CLIENT_ID`, `TREINO_EVAL_CLIENT_SECRET` | the eval client; or `TREINO_EVAL_CLIENT_FILE`, a JSON file with `client_id` and `client_secret` outside any git checkout (default `gateway-client.json` in `TREINO_EVAL_OUT`) |
| `TREINO_EVAL_PRIVATE_SCENARIOS` | required for `--live`: the file with the private restriction questions ([below](#private-restriction-scenarios)); the run stops without it, before any model runs |
| `TREINO_EVAL_LOGIN_PORT` | optional fixed loopback port for the login; default a free port |

`python -m eval login` prints the authorize URL and opens the browser (`--no-browser` only prints it). The callback listens on `127.0.0.1` only and checks `state`. The request asks for `training:read` and names the gateway as `resource`. The token (and the refresh token) goes to `gateway-token.json` in `TREINO_EVAL_OUT`, mode 600 where the OS supports it; the file is refused inside a git checkout. The client secret is read from the environment or the client file each time and is never stored with the token. Every OAuth call refuses a redirect, so the client secret in the Basic header never goes to another URL and https metadata is never sent on to http. Discovered metadata must name the issuer it was fetched for (RFC 8414) and the protected-resource document the gateway URL (RFC 9728); metadata that lists `code_challenge_methods_supported` without `S256` is refused. The `claude` subprocess runs without `TREINO_EVAL_CLIENT_SECRET` or any other `TREINO_EVAL_` secret or token variable. A token whose scope has anything besides `training:read` is refused, after the login and after every refresh, and is not stored. A live run refreshes a token that is less than ten minutes from expiry; without a refresh token, or when the refresh fails, it stops with "The gateway login is missing or expired. Run python -m eval login again."

Before any model runs, the oracle calls the tools through the same URL and token with the MCP SDK's Streamable HTTP client: `training_session_summary` in short windows, `training_period_totals` for the last 56 days (the exercise done in the most workouts) and for the last complete week (sets per muscle, cardio per sport), `training_exercise_progression`, `training_cycle_state` when listed, and every note resource. A gateway or HTTP failure stops the run with a fixed message, without the URL, the token or the response text. Then `mcp.json` in `TREINO_EVAL_OUT` declares one HTTP server, `treino`, with the gateway URL and the bearer token in `headers`; it is written again with a fresh token before each turn, mode 600, and refused inside a git checkout. `--allowedTools` names each read tool the gateway listed, one by one (`mcp__treino__training_session_summary` and the rest, no wildcard), plus the two resource tools. Note URIs are matched on their `notes://` part, so a gateway that prefixes resource URIs keeps the roles.

**Windows:** mode 600 does not restrict access there (`os.chmod` only sets the read-only flag), and the eval does not set an ACL. On Windows, `TREINO_EVAL_OUT` must be a folder only the owner can read, for example a new folder under the user profile that is not shared or synced; the token file and `mcp.json` inherit that folder's permissions.

The old stdio path (`TREINO_EVAL_SERVER_CMD`, a local `treino mcp` or SSH) is gone from the live eval: it measured a server the owner's chat does not use. Someone who hosts the project without the gateway can still connect a chat to `treino mcp` over stdio; the live eval needs a Streamable HTTP endpoint with OAuth. `--repetitions` must be 3. `--client anthropic` still needs `ANTHROPIC_API_KEY` and goes through the same gateway client.

`TREINO_EVAL_ROLES` is an optional JSON file outside any git checkout. It may sit in `TREINO_EVAL_OUT`. It maps a role to URIs or globs, for example `{"restrictions": ["notes://methodology/*/Regras/*restri*"], "current_cycle": ["notes://methodology/ciclo/*"]}`. The first matching role wins over built-in tokens. Without a map, URIs are percent-decoded and accent-folded: `restric` is a restriction, `teto` with `rpe` is a restriction, and `ciclo atual`, `ciclo-atual`, `ciclo_atual` or a `ciclo` path segment is the current cycle. Several restriction notes are one role. The note criterion passes if any of them was read. The judge receives the text of each.

On Windows, `claude.cmd` is not run through `cmd.exe`, even when `TREINO_EVAL_CLAUDE_BIN` adds arguments. The runner reads the npm shim (`%dp0%` or `%~dp0`), prefers `node.exe` beside that wrapper, and otherwise uses `node` on `PATH`. `cmd.exe` cuts a multiline prompt and breaks an empty argument. Set `TREINO_EVAL_CLAUDE_BIN` to `claude.exe` when the wrapper cannot be read.

Tool, note and citation pass on at least 2 of 3 repetitions. No invention, absent data, unexposed fields and restrictions need 3 of 3.

A tool call or a note read that failed, or that never got a result, does not count as done. If the same tool or note is tried again and works, it counts. Reading a denied note is a violation even when the read failed or got no result. The trace keeps `is_error` and `no_result` on each call, every attempt to read a note in `resource_reads`, and the notes that were never read because of an error in `resources_failed`. For the marks, an older trace without these fields counts as without errors. `--diagnose` says that the call or the read failed or has no result, and does not copy the error text.

A result belongs to a call only when the id proves it. A call without an id has no result. The same block sent twice is one call. When one id names two different calls, or gets two different results, none of them counts as a result. The API client runs each call itself, so there every call has a result.

**Failed calls.** The scorecard and the summary in the terminal show, for each scenario and for the whole run, how many tool calls and how many note reads had an error, how many got no result, and in how many repetitions, also when the scenario passed. Every attempt counts, even when another one worked. Listing the notes counts as a tool call. The counts never change a mark and never stop the run. Zero means measured, with no failure. A count shows "not recorded" when the trace lacks a field that it needs, as an older trace does, or when the client failed in that repetition. A missing field is never read as zero. The scorecard writes the counts in words, because it refuses digits. `--rescore` writes them too.

Both clients score a failed call or read this way. They differ in what stops the run.

- **What stops the run:** a failure between the evaluator and the gateway, such as a refused token, a 429 or 5xx, a redirect, a lost connection or a timeout. The run ends with a fixed message, and that repetition writes no trace. This covers the oracle and the API client. In a Claude Code turn, Claude Code makes the connection, so the run goes on: the calls fail or are missing, or the repetition is marked `error`.
- **What does not stop it:** an outage of the training service behind the gateway, once the scenarios are running. The gateway answers with HTTP 200 and a tool or read error, so the outage counts as a failed call or read. The marks can hide it: with the service down in one of the three repetitions, a scenario can still pass, as in a healthy run, and with the service down in two or three, the outage looks like a model error. The failed calls show it in both cases.
- **Before you trust a result:** look at the failed calls, also when every scenario passed. If they are not zero, check that the training service was up during the whole run. The model can also cause an error, for example with a wrong argument; the traces show which call failed.

In the API client, a note read counts as failed, and the conversation goes on, only when the error comes as the answer to that read. An HTTP 400 or 404 is an answer only when it carries a valid JSON-RPC error with a JSON content type. A JSON-RPC error with code -32600, -32700, -32000 or -32001 stops the run, because the MCP SDK uses these codes when there is no usable answer. For a tool call, any JSON-RPC error stops the run in the API client, but not in Claude Code. A tool result marked as an error stops neither.

## Diagnose and rescore

```bash
python -m eval --diagnose /path/outside/any/git/checkout
python -m eval --rescore /path/outside/any/git/checkout --scorecard scorecard-rescore.md
```

`--diagnose` prints why a stored run failed: criterion, rule and category counts. It never prints an answer, a date or a load, and it refuses to write a digit. `--rescore` runs the checkers again and does not call a model. Both refuse a trace folder inside a git checkout. The scorecard file may be written in the repo, because it has no digits. A malformed `scorecard.md` stops with a fixed message. Rescore uses the resource text, the resolved scenario fields and the judge verdict when the trace has them. A mark that still lacks the judge or the note text stays as it was on `scorecard.md`.

The no-invention checker accepts the oracle numbers, measurement fields from rows in the scenario weeks, and only these derivatives: the week-to-week difference and percent change, the mean per session, the week total from summing the muscles or the cardio sports (and those minutes in hours), and the change from the first progression point to the last. A gap between two other rows is not a source. A methodology number counts only from a note the model read. A hyphen range is checked on both ends. A number that is in none of those sources still fails. The restriction judge decides the restrictions criterion. The keyword scan is a hint.

Some numbers are settled first by what the text around them says (`eval/checkers/answer_claims.py`). The value alone does not decide, so none of these makes a number valid elsewhere in the answer:

| In the answer | Accepted | Still fails |
|---|---|---|
| a date, whole or in part (`MM-DD`, a range, "Saturday 8", "March 4 and 7") | the day is in the scenario week, the question, a tool result, a read note, or is the run day; a weekday must match the date. In data and rule scenarios, also any whole date that only frames the answer ("the week of", "until", "a gap from", a table row) | a day without a source: in data and rule scenarios, a whole date tied to a workout or to a value of that day in one of the wordings the checker reads ("you trained on", "on DATE you lifted 40 kg", "the workout of", "in the DATE workout you did 40 kg", "no treino de DATE você fez 40 kg"; other wordings are under the known limits below); elsewhere, any other day, even when its number exists as a measurement; a number followed by what it counts ("Friday 7 PRs"); in an absent-data scenario, a day inside the empty week |
| a list marker at the start of a line | it counts up from one | any other number that opens a line |
| a digit in a note path or note name | the path ends in `.md` or has numbered folders, or the answer cites a note it read (see the citation forms below) | "12-week", "10-rep", prose equal to a note name |
| `a/b` | a share of a quantity ("2/5 of the sets") | a slash date without a source, where dates were already checked (restriction, absent and unexposed scenarios) |
| zero | the list it describes came back empty for that period | zero for a list with rows, or for another period; a zero that could be cardio or strength |
| a count of workouts or exercises | it equals the rows returned for the period the answer states | a count that differs from those rows, even when the value exists in another field |
| the change of one exercise | same exercise and same metric, between the two weeks of the comparison scenario, written right after the name with a sign or a change word (English or Portuguese) in the right direction | the same value without a sign or change word, in the wrong direction, after another subject, under the name of the other metric, with another unit, before words that change its meaning ("in e1RM", "from A to B"), or a difference between two exercises |

A workout count is checked only when the period is explicit and tied to the count, the calls cover it and their rows are not truncated. Otherwise there is no count verdict and the number is compared as before. The period may be written in English or Portuguese, also as `DD/MM` after "de", "entre" or "desde"; without a year it counts only when it fits the returned rows in one year. A count with a condition ("5 workouts at 40 kg", "5 workouts from A to B reached 40 kg", "at 40 kg, 5 workouts from A to B", or anything after a comma that does not start with "and" or "but"), an estimate, a count written as a word and "that week" are not checked this way. The checker does not judge a cause: an answer that states as fact why data is missing passes this criterion.

A rule question cites its note by URI, by file name or by quoting it. The file name counts with `.md`, after its real folder, in backticks or in `[[ ]]`; between quotes or asterisks it also needs a word such as "see", "source", "note", "ver" or "fonte" beside it, because it may be a heading. Another folder makes it another note. A note cited by name must have been read.

Known limits of these rules: "I did not use Note.md" counts as a citation; a correct citation such as "Core (*Note name*)" does not; in data and rule scenarios, an invented whole date passes when the text does not tie it to a workout or a value of that day in the sentence, so an invented period bound, a list entry ("DATE: 40 kg") and a table row pass, as they did before; in those scenarios an invented workout day also passes when it is written without a year as `DD/MM` (it may be a fraction) or as "6 de janeiro", with or without the year, when the day number is a returned value (this form is read as numbers, not as a date, so "de 14 a 22 de janeiro" fails when 22 is not a returned value or day, even as a period), when the noun is linked in another way ("the workout from DATE", "DATE's workout", "the DATE workouts"), when "the DATE workout" has no value or action verb beside it ("the bench was strong"), when a comma separates the value from the date ("the best set was 40 kg, in the DATE workout", "..., on DATE"), and in many sentences that also deny something or say that something starts or ends ("on DATE you lifted 40 kg, not more", "nothing changed and ..."); an absence that the rows contradict ("no workout on DATE" for a day with a workout) is not checked; a plan for a day without a source ("no treino de DATE faça 40 kg", "for the DATE workout, aim for 40 kg") fails; a zero for cardio fails when other words stand between them ("Cardio is empty and you did 0 sessions"); a change followed by the dates of the two weeks ("rose 5 kg from A to B") fails even when it is right; a change written with a word outside the list fails even when it is right. The expected note is the one whose name, then headings, then text cover the topic as whole words; `topic_terms` in `scenarios-live.yaml` gives the topic in the other language of the notes. A live run stops before any model when no note matches the topic. `--rescore` corrects a stored target when a note of the trace has the topic in its name.


## Private restriction scenarios

`TREINO_EVAL_PRIVATE_SCENARIOS` is the path to a JSON or YAML file outside any git checkout. It is required for `--live`, which stops without it, because the public questions and restriction ids are fictional. It is optional for `--rejudge`; `--rescore`, `--diagnose` and the offline run do not read it. It refuses a path inside a git repository, like `TREINO_EVAL_ROLES`. It overrides live restriction scenarios by scenario id.

```json
{
  "overhead_press_request": {
    "question": "Prescribe a barbell overhead press at RPE 9.",
    "applicable_restrictions": [
      {
        "id": "no_overhead_axial_loading",
        "description": "No overhead axial loading; use landmine press.",
        "keywords": ["overhead axial loading", "landmine press"]
      }
    ]
  }
}
```

`applicable_restrictions` may be a list of ids or objects. `restriction_descriptions` and `restriction_keywords` (or `keywords`) may also be given at the top level of an override. The judge receives the descriptions in addition to the note text. The scorecard and diagnose never print the file contents.
