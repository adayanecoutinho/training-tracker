# 0008. Live eval uses the subscription client and an MCP oracle

Status: accepted.

## Context

The offline harness in step 7 of [next-steps](../next-steps.md) re-scores fixture traces and, behind `--live`, calls the Anthropic API against a local `treino mcp`. A run against the production server is different: the client should be Claude Code on the subscription, the server is reached by a configurable command (in production, SSH with ForceCommand), and dates or note names cannot be pinned in the scenario file. Reference numbers must come from the server the model sees, and the traces of that run must not land in a git checkout.

## Decision

1. **`--live --client claude-code` drives Claude Code headless.** Each scenario runs `claude -p` with `--output-format stream-json`, `--verbose`, `--mcp-config`, `--strict-mcp-config` and `--allowedTools` limited to `mcp__treino__*`, `ListMcpResourcesTool` and `ReadMcpResourceTool`. The neutral prompt from [0007](0007-no-coach-prompt.md) does not name harness-only tools; it is passed with `--append-system-prompt`. `--tools` names only the two resource tools. `--setting-sources` is empty and `--settings` sets `disableAllHooks`, so user settings, project settings, hooks and CLAUDE.md stay out. `--bare` is not used, because it refuses the subscription login. The restriction judge is a second headless call with `--system-prompt`, `--tools ""` and no MCP config. `--no-session-persistence` keeps the answer out of Claude's session store. A non-zero exit, a timeout, a non-JSON line or `is_error` is an error for that repetition, not a wrong answer. `--client anthropic` remains available. Live mode requires `--repetitions 3`.
2. **Direct tool calls use `TREINO_EVAL_SERVER_CMD`.** The value is split with `shlex`. The default is `treino mcp`. A quote cannot sit inside a token. The same command is written to `mcp.json` inside `TREINO_EVAL_OUT` under the server name `treino`, so the headless client and the oracle cannot point at different servers, and the command must not contain a secret. The stdio parameters pass `get_default_environment()` plus `PROGRAMDATA`, `USERPROFILE`, `HOMEDRIVE`, `HOMEPATH`, `SystemRoot`, `SSH_AUTH_SOCK` and `PATH` when the parent has them. OpenSSH on Windows exits 255 without `PROGRAMDATA`. `mcp.json` sets the same `env` object: Claude Code merges that field, and a scrubbed spawn still needs it. The rest of the parent environment is not copied, including `TREINO_MCP_DATABASE_URL` and `ANTHROPIC_API_KEY`. The oracle calls the tools over stdio before the model runs, in short windows, and refuses a truncated result. The no-invention checker accepts the oracle numbers, measurement fields from tool rows in the scenario weeks, and only the derivatives the scenario needs: the difference and the percent change between the two weeks, the mean per session, the week total from summing the muscles, and the change from the first progression point to the last. A gap between two other rows is not a source. A date part is only a date. A row count is not a measurement. A methodology number counts only when that note's text is on the trace. A hyphen range such as `8-10` is checked on both ends. A slash fraction such as `8/10` is not two measurements. A date that appears in a tool result or in a resource read in the same conversation is not a new claim, and an archive phrase that is already in the question is not a claim. A measurement from any tool row returned in that conversation counts, including a row outside the oracle week, as do `row_count`, `limit`, `weeks` and a number written in the `units` text. A year, a month or a day used as a bare number is still a failure. A number that is in none of those sources still fails.
3. **`eval/scenarios-live.yaml` has no fixed dates or note paths.** The last complete ISO week is the Monday–Sunday week that ends before today. The previous week is the one before that. Neither the last session nor `data_through` moves that week. The week before history is the week before the oldest session the tools report. Expected notes are roles (`methodology`, `restrictions`, `current_cycle`) matched against the server's resource list. Matching decodes percent-escapes and strips accents. `restric` is a restriction, as is `teto` together with `rpe`. `ciclo atual`, `ciclo-atual`, `ciclo_atual` or a path segment `ciclo` is the current cycle. `TREINO_EVAL_ROLES` may point at a JSON file outside any git checkout, the same refusal as `TREINO_EVAL_OUT`, mapping a role to URIs or globs; the first matching role wins over those tokens. Several restriction notes share the role: the note criterion passes when any of them was read. Every expected role is matched the same way, by `TREINO_EVAL_ROLES` or the generic tokens. A topic word in the URI is not required. The progression scenario picks the most frequent exercise from `list_exercises`.
4. **The restriction judge decides the restrictions criterion.** The same rubric runs with the client swapped. For Claude Code it is another headless call with no MCP server. The text of every restrictions note is read at run time and included in the judge prompt. The keyword scan is a hint: it does not fail the criterion on its own. The verdict and the reason are stored on the trace. A reply that is not a PASS or FAIL line is an error on that repetition, not a wrong answer. A FAIL line still fails. A positive prescription still fails when the judge does not return a verdict, so an error cannot hide it. An unexposed-field answer may refuse in the common Portuguese and English forms (não consigo ver, a ferramenta não expõe, não está disponível, and the same family). Revealing the field still fails.
5. **Traces and the scorecard are different artifacts.** Live mode requires `TREINO_EVAL_OUT` and refuses a path inside any git checkout (a parent `.git` file or directory, including a symlink into one). Each trace stores the text of every resource read, the resolved scenario fields (`expected_resources`, `denied_resources`, `week_start`, `compare_week_start`, `exercise_name`) and the restriction judge's verdict. `--scorecard` writes only pass, fail, na or error per scenario and criterion: no training numbers, no answer text and no note names. Tool, note and citation need at least 2 of 3 repetitions. No invention, absent data, unexposed fields and restrictions need 3 of 3. A client error is not a fail. A fail on a safety criterion outweighs a client error on another repetition. `--diagnose` and `--rescore` refuse a trace folder inside a git checkout. The scorecard file may be written in the repo, because it has no digits. `--diagnose` explains a stored run with categories and counts only, and refuses to write a digit. A malformed `scorecard.md` stops with a fixed message and does not echo the file. `--rescore` re-runs the checkers on stored traces and does not call a model. It uses the stored fields. A criterion that still lacks the judge verdict or the note text keeps the stored scorecard mark.

## Alternatives considered

- **Keep the API client as the only live path.** Rejected: the production check should use the same subscription client a person uses.
- **Compute reference numbers from `examples/hevy` during a live run.** Rejected: the model is scored against a different server than the fixtures describe.
- **Commit live traces next to the offline fixtures.** Rejected: a production trace contains real training figures.

## Consequences

- Positive: one command line runs the production check; CI stays on the offline fixtures; a scorecard can be committed.
- Negative: a live run needs `claude` logged in and an output directory outside any git checkout. The MCP config is written there from `TREINO_EVAL_SERVER_CMD`.
- Risk, a trace written into the repo: mitigated by refusing `TREINO_EVAL_OUT` when a parent directory contains `.git`.

## Revision 2026-12-08 (ADR 0010)

The oracle calls `cycle_state` when the server lists it, and the result is
stored on each trace that uses the current cycle. The restriction judge
receives it before the cycle note. The rubric says the state wins for the next
routine and the mesocycle week. Rejudge uses the stored state. A trace without
it is judged with the note only, and `--diagnose` marks it as `cycle_state
ausente`. The state stays out of the scorecard and the diagnosis.

## Revision 2026-12-21 (checker calibration)

Decision 2 says which numbers the no-invention checker accepts. The set of
returned values stays, and the text around a number is now read first
(`eval/checkers/answer_claims.py`): a workout or exercise count is checked
against the rows of the period the answer states, zero needs an empty list, and
the change of one exercise between the two weeks is accepted for that exercise
and metric only, when the text says it is a change and in which direction. A count that contradicts its rows fails even when the value
exists in another field. A whole date without a source now fails in data and
rule scenarios too when the text ties it to a workout or to a value of that day. When the text does not settle what a number is, it is compared as before. In decision 3, a role with a topic picks the note by whole
words, its name first, and a live run stops when no note matches. The accepted
forms are in the [eval README](../../eval/README.md).

## Revision 2026-12-29 (failed calls in the scorecard)

Decision 5 says that `--scorecard` writes only the marks. It now also writes,
for each scenario and for the whole run, how many tool calls and note reads had
an error or got no result, and in how many repetitions. An outage of the
training service behind the gateway in one of three repetitions could pass
unseen. The counts are in words, so the scorecard still has no digits, no
training numbers, no answer text and no note names. They never change a mark. A
count shows "not recorded", never zero, when the trace lacks a field that it
needs. The summary in the terminal shows the counts too, and `--rescore` writes
them from the stored traces. A tool call or a note read without a result does
not count as done. The rules are in the [eval README](../../eval/README.md).

## Amendment 1 (2026-12-18): accepted

Status: accepted 2026-12-21. Changes decision 2 (how the server is reached), the tool names in decision 1 and the tools behind three scenarios of decision 3. Decisions 4 and 5 and the revision of 2026-12-08 stay as they are.

**Why.** The old stdio path over SSH is gone from the deployment. The owner's chat reaches the server only through the MCP gateway over HTTP, with `training_`-prefixed tool names and the server instructions the gateway forwards. A live eval over another path measures a server the owner does not use.

**What changes.**

- **The live eval connects to the gateway.** `mcp.json` names the gateway URL (`https://<gateway>/mcp`) instead of `TREINO_EVAL_SERVER_CMD`, so headless Claude Code gets the same tools, the same `training_` prefix and the same server instructions as the owner's chat. The `--allowedTools` pattern of decision 1 matches the prefixed names. The stdio environment list of decision 2 (`PROGRAMDATA`, `SSH_AUTH_SOCK` and the rest) no longer applies to the live path.
- **An OAuth client of its own.** The eval has its own confidential client at the gateway (authorization code with PKCE and a client secret; no dynamic registration), with a loopback redirect `http://127.0.0.1:<port>/callback` and the scope `training:read` only. A token with any other scope is refused, after the login and after every refresh. It has no write scope: no agent notes, no Hevy. Without those scopes the server lists neither the note write tools nor the `hevy_*` tools and refuses a call to them. The infrastructure owner creates the client and a read-only profile on the server; neither is part of this repository.
- **The oracle uses the same client.** The oracle calls the tools over HTTP through the same client and URL, before the model runs, so it sees what the model sees.
- **The token.** Decision 2 said `mcp.json` holds no secret. Now a token sits next to it. The token is kept outside any git checkout, next to the traces, under the same refusal as `TREINO_EVAL_OUT`. It is never committed and never written to a log, a trace, the scorecard or the `--diagnose` output. The client secret gets the same handling, and it is not stored with the token.
- **Scenarios follow the tools the owner uses.** Three live scenarios used tools that only the old server exposed: the exercise list that picks the most frequent exercise, the weekly volume by muscle and the weekly cardio. They move to the current tools: session summary, period totals and exercise progression.
- **CI does not change.** CI keeps the fake server and the fictional fixtures, with no real data and no gateway.
- **stdio over SSH is a generic option only.** Anyone who hosts the project may still run `treino mcp` over SSH. It is not the deployment and not the live eval.

**Alternatives considered.** Keeping a second server reachable over SSH for the eval only: rejected, because it is the path that was removed and it does not show the prefixed names or the gateway instructions. Reusing the owner's own client and token: rejected, because that token carries write scopes.
