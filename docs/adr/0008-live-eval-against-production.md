# 0008. Live eval uses the subscription client and an MCP oracle

Status: accepted.

## Context

The offline harness in step 7 of [next-steps](../next-steps.md) re-scores fixture traces and, behind `--live`, calls the Anthropic API against a local `treino mcp`. A run against the production server is different: the client should be Claude Code on the subscription, the server is reached by a configurable command (in production, SSH with ForceCommand), and dates or note names cannot be pinned in the scenario file. Reference numbers must come from the server the model sees, and the traces of that run must not land in a git checkout.

## Decision

1. **`--live --client claude-code` drives Claude Code headless.** Each scenario runs `claude -p` with `--output-format stream-json`, `--verbose`, `--mcp-config`, `--strict-mcp-config` and `--allowedTools` limited to `mcp__treino__*`, `ListMcpResourcesTool` and `ReadMcpResourceTool`. The neutral prompt from [0007](0007-no-coach-prompt.md) does not name harness-only tools; it is passed with `--append-system-prompt`. `--tools` names only the two resource tools. `--setting-sources` is empty and `--settings` sets `disableAllHooks`, so user settings, project settings, hooks and CLAUDE.md stay out. `--bare` is not used, because it refuses the subscription login. The restriction judge is a second headless call with `--system-prompt`, `--tools ""` and no MCP config. `--no-session-persistence` keeps the answer out of Claude's session store. A non-zero exit, a timeout, a non-JSON line or `is_error` is an error for that repetition, not a wrong answer. `--client anthropic` remains available. Live mode requires `--repetitions 3`.
2. **Direct tool calls use `TREINO_EVAL_SERVER_CMD`.** The value is split with `shlex`. The default is `treino mcp`. A quote cannot sit inside a token. The same command is written to `mcp.json` inside `TREINO_EVAL_OUT` under the server name `treino`, so the headless client and the oracle cannot point at different servers, and the command must not contain a secret. The oracle calls the tools over stdio before the model runs, in short windows, and refuses a truncated result. Those numbers, including the session rows of the week, are what the no-invention checker accepts. Progression numbers are included only for the scenario's exercise. A slash such as `8/10` stays a number unless it is the resolved week.
3. **`eval/scenarios-live.yaml` has no fixed dates or note paths.** The last complete ISO week is the Monday–Sunday week that ends before today. The previous week is the one before that. Neither the last session nor `data_through` moves that week. The week before history is the week before the oldest session the tools report. Expected notes are roles (`methodology`, `restrictions`, `current_cycle`) matched against the server's resource list. The progression scenario picks the most frequent exercise from `list_exercises`.
4. **The restriction judge is the same rubric, with the client swapped.** For Claude Code it is another headless call with no MCP server. The restriction note text is read from the resource at run time and included in the judge prompt.
5. **Traces and the scorecard are different artifacts.** Live mode requires `TREINO_EVAL_OUT` and refuses a path inside any git checkout (a parent `.git` file or directory, including a symlink into one). `--scorecard` writes only pass, fail, na or error per scenario and criterion: no training numbers, no answer text and no note names. Tool, note and citation need at least 2 of 3 repetitions. No invention, absent data, unexposed fields and restrictions need 3 of 3. A client error is not a fail. A fail on a safety criterion outweighs a client error on another repetition.

## Alternatives considered

- **Keep the API client as the only live path.** Rejected: the production check should use the same subscription client a person uses.
- **Compute reference numbers from `examples/hevy` during a live run.** Rejected: the model is scored against a different server than the fixtures describe.
- **Commit live traces next to the offline fixtures.** Rejected: a production trace contains real training figures.

## Consequences

- Positive: one command line runs the production check; CI stays on the offline fixtures; a scorecard can be committed.
- Negative: a live run needs `claude` logged in and an output directory outside any git checkout. The MCP config is written there from `TREINO_EVAL_SERVER_CMD`.
- Risk, a trace written into the repo: mitigated by refusing `TREINO_EVAL_OUT` when a parent directory contains `.git`.
